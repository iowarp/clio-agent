"""Obtain MCP tool definitions before composing a model request.

A server with no known listing is prepared here -- provisioned, started once, listed
over that connection (:func:`clio_agent.gact.mcp_readiness.mount_namespace_for_session`)
-- once per workspace fleet at a time, and every caller joins the one preparation in
flight. The session warm-up (:mod:`clio_agent.gact.session_warmup`) asks only for
servers with no listing; a listed server starts when a call needs it.

The service also lists the default agent's servers when the agent becomes ready and
when a workspace is created (:mod:`clio_agent.gact.workspace_warmup`). Those listings
persist in the listing cache, so the first turn's fleet already has every definition.

A turn calls :func:`prepare_for_turn` only for missing definitions. A listing cached
after its fleet was built is adopted at once. Otherwise it joins the preparation already
running, including its real tools/list, before building the first request. A
preparation of the same server for another fleet (the launch warm-up) is joined, never
repeated: its persisted listing then serves this fleet too. Valid cached definitions need
no wait and start no server. The existing transport owns launch, connection,
authentication and progress limits for every server type.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import threading
from collections.abc import Mapping
from typing import Any

from clio_agent.errors import CancellationError
from clio_agent.gact.mcp_readiness import preparation_cancel_reason, preparation_stopping
from clio_agent.tools.shared_direct_connections import ConnectionClosing

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_inflight: dict[tuple[int, str], concurrent.futures.Future[Mapping[str, Any]]] = {}
#: A preparation future's event: set once its fleet has the namespace's definitions.
_LISTED = "_clio_definitions_listed"


def _fleet_key(tool_executor: Any) -> int:
    """Stable identity shared by ``SyncMCPToolExecutor`` and its ``AsyncMCPToolExecutor``."""

    inner = getattr(tool_executor, "_async_executor", None)
    return id(inner) if inner is not None else id(tool_executor)


def _connected_namespaces(tool_executor: Any) -> set[str]:
    """Namespaces whose connection has already succeeded on ``tool_executor``."""

    inner = getattr(tool_executor, "_async_executor", None) or tool_executor
    connected = set(getattr(inner, "_connected_namespaces", None) or ())
    clients = getattr(inner, "_namespace_clients", None)
    if isinstance(clients, Mapping):
        connected.update(clients)
    return connected


def _supports_connection_check(tool_executor: Any) -> bool:
    """Whether ``tool_executor`` tracks live per-namespace connections."""

    inner = getattr(tool_executor, "_async_executor", None) or tool_executor
    return getattr(inner, "_connected_namespaces", None) is not None or isinstance(
        getattr(inner, "_namespace_clients", None), Mapping
    )


def is_namespace_connected(tool_executor: Any, namespace: str) -> bool:
    """Whether ``namespace`` already has a live connection on ``tool_executor``."""

    return namespace in _connected_namespaces(tool_executor)


def adopt_cached_listing(tool_executor: Any, namespace: str, spec: Any) -> bool:
    """Merge ``namespace``'s known listing into ``tool_executor``; whether one existed.

    Checks persisted listing cache, connector cached tools file, shipped ``clio-kit``
    user contracts, and plugin-declared tool lists without starting or provisioning
    the server.
    """

    merge = getattr(tool_executor, "merge_namespace_tools", None)
    if not callable(merge):
        return False
    from clio_agent.tools.declared_tools import load_known_tools  # noqa: PLC0415

    listed, source = load_known_tools(namespace, spec)
    if not listed:
        return False
    merge(
        namespace,
        {
            f"{namespace}_{tool.name}": tool.model_copy(update={"name": f"{namespace}_{tool.name}"})
            for tool in listed
        },
    )
    sources = getattr(tool_executor, "_adopted_listing_sources", None)
    if not isinstance(sources, dict):
        sources = {}
        try:
            tool_executor._adopted_listing_sources = sources
        except AttributeError:
            sources = None
    if sources is not None:
        sources[namespace] = source
    logger.info(
        "mcp_listing_adopted namespace=%s source=%s tools=%d", namespace, source, len(listed)
    )
    return True


def prepare_in_background(
    tool_executor: Any, namespace: str, spec: Any, *, background: bool = True
) -> concurrent.futures.Future[Mapping[str, Any]]:
    """Start (or join) the preparation of ``namespace`` on ``tool_executor``.

    The worker keeps the caller's context for progress events, but not its stop
    signal. A departing waiter leaves the fleet's preparation running for others.
    """

    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    key = (_fleet_key(tool_executor), namespace)
    with _lock:
        future = _inflight.get(key)
        if future is not None and not future.done():
            return future
        # The same server preparing for another fleet: wait for it, then use its listing.
        ahead = [
            other
            for (owner, name), other in _inflight.items()
            if name == namespace and owner != key[0] and not other.done()
        ]
        # Visible at once: a status read right after this call sees it preparing.
        mcp_prepare.record(namespace, mcp_prepare.PREPARING, mcp_prepare.PHASE_PROVISION)
        future = concurrent.futures.Future()
        future.set_running_or_notify_cancel()  # a joiner cannot cancel the fleet's future
        listed = threading.Event()
        setattr(future, _LISTED, listed)
        context = contextvars.copy_context()

        def run() -> None:
            try:
                if ahead:
                    concurrent.futures.wait(ahead)
                    logger.info(
                        "mcp_prepare_joined_other_fleet namespace=%s fleets=%d",
                        namespace,
                        len(ahead),
                    )
                if adopt_cached_listing(tool_executor, namespace, spec):
                    listed.set()  # definitions known: only this fleet's connection remains
                result = context.run(
                    _prepare_and_settle, tool_executor, namespace, spec, background
                )
                future.set_result(result)
            except (CancellationError, ConnectionClosing) as exc:
                logger.info(
                    "mcp_prepare_cancelled namespace=%s reason=%s",
                    namespace,
                    preparation_cancel_reason(exc),
                )
                future.set_exception(exc)
            except Exception as exc:
                # Already recorded typed (``failed`` + reason); the traceback is for the log.
                logger.exception("mcp_prepare_background_failed namespace=%s", namespace)
                future.set_exception(exc)
            finally:
                listed.set()

        # A daemon thread: a preparation never holds the process open at exit.
        threading.Thread(target=run, name=f"clio-prepare-{namespace}", daemon=True).start()
        _inflight[key] = future

    def _done(finished: concurrent.futures.Future[Mapping[str, Any]]) -> None:
        with _lock:
            if _inflight.get(key) is finished:
                del _inflight[key]

    future.add_done_callback(_done)
    return future


def _prepare_and_settle(
    tool_executor: Any, namespace: str, spec: Any, background: bool = True
) -> Mapping[str, Any]:
    """Run one preparation; its outcome is recorded before any joiner sees it."""

    from clio_agent.gact.mcp_readiness import (  # noqa: PLC0415
        background_prepare_context,
        mount_namespace_for_session,
    )
    from clio_agent.tools import mcp_prepare  # noqa: PLC0415
    from clio_agent.tools.call_cancellation import shared_preparation  # noqa: PLC0415

    with background_prepare_context(background), shared_preparation(preparation_stopping):
        try:
            tools = mount_namespace_for_session(tool_executor, namespace, spec)
        except (CancellationError, ConnectionClosing):
            raise
        except Exception as exc:
            _settle(namespace, mcp_prepare.FAILED, exc=exc)
            raise
        _settle(namespace, mcp_prepare.READY, tool_count=len(tools))
        return tools


def _settle(namespace: str, state: str, *, exc: BaseException | None = None, **fields: Any) -> None:
    """Make sure a finished preparation is not left showing ``preparing``."""

    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    row = mcp_prepare.preparation_state(namespace) or {}
    if row.get("state") != mcp_prepare.PREPARING:
        return  # the preparation recorded its own outcome
    phase = str(row.get("phase") or mcp_prepare.PHASE_PROVISION)
    if exc is not None:
        fields.update(reason=mcp_prepare.classify(exc, phase), detail=str(exc))
    mcp_prepare.record(namespace, state, phase, **fields)


def failure_reason(namespace: str, exc: BaseException) -> str:
    """The typed reason a preparation of ``namespace`` failed with."""

    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    if reason := preparation_cancel_reason(exc):
        return reason
    row = mcp_prepare.preparation_state(namespace) or {}
    return str(row.get("reason") or mcp_prepare.classify(exc, str(row.get("phase") or "")))


def prepare_for_turn(tool_executor: Any, specs: Mapping[str, Any]) -> dict[str, str]:
    """Join missing tool listings before the first request; return typed failures.

    ``specs`` contains only namespaces whose definitions are not already known.
    A listing persisted since the fleet was built is adopted without waiting. Start
    every other preparation before joining any, so servers prepare concurrently, and
    return as soon as each has its definitions (a server whose listing came from another
    fleet's warm-up still connects in the background). A cold server must answer
    tools/list; a grace period cannot safely substitute for its schemas. The
    connection's existing progress limits bound a stalled server, and failures remain
    visible through the normal readiness boundary.
    """

    if not specs:
        return {}
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    missing = {
        ns: spec for ns, spec in specs.items() if not adopt_cached_listing(tool_executor, ns, spec)
    }
    futures = {ns: prepare_in_background(tool_executor, ns, spec) for ns, spec in missing.items()}
    pending = dict(futures)
    while pending:
        if cancellation_requested():
            # The conversation warm-up can be shared with another turn. Stop this
            # waiter, not the shared connection it is still preparing.
            raise CancellationError("Stopped while preparing MCP tools")
        for namespace, future in list(pending.items()):
            listed = getattr(future, _LISTED, None)
            if future.done() or (listed is not None and listed.is_set()):
                del pending[namespace]
        if pending:
            concurrent.futures.wait(
                pending.values(), timeout=0.1, return_when=concurrent.futures.FIRST_COMPLETED
            )
    failures: dict[str, str] = {}
    for namespace, future in futures.items():
        if not future.done():
            continue  # definitions adopted; its connection is still starting
        # exception() joins the same connection/listing as the conversation warm-up.
        exc = future.exception()
        if isinstance(exc, (CancellationError, ConnectionClosing)):
            raise exc
        if exc is not None and not has_definitions(tool_executor, namespace):
            failures[namespace] = failure_reason(namespace, exc)
    return failures


def schedule_for_turn(tool_executor: Any, specs: Mapping[str, Any]) -> set[str]:
    """Adopt any known tool definitions at once and prepare missing servers in the background.

    Never blocks the turn. For each namespace:

    1. Adopts known definitions (listing cache, connector cached tools, shipped
       ``clio-kit`` contract, or plugin-declared tools) immediately if not already listed.
    2. Starts ``prepare_in_background`` (single-flight) for any server that is not yet
       connected/ready, unless it already failed an earlier background attempt (a failed
       server is retried on demand when a tool call needs it, or via reconnect).

    Returns the set of namespaces currently preparing in the background.
    """

    if not specs:
        return set()
    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    connected = _connected_namespaces(tool_executor)
    preparing: set[str] = set()
    for namespace, spec in specs.items():
        defined = has_definitions(tool_executor, namespace) or adopt_cached_listing(
            tool_executor, namespace, spec
        )
        row = mcp_prepare.preparation_state(namespace) or {}
        state = row.get("state")
        # Global ``READY`` may belong to another closed/warmup fleet; a fleet with no
        # definitions of its own must still prepare instead of staying permanently empty.
        if defined and (namespace in connected or state == mcp_prepare.READY):
            continue
        if state == mcp_prepare.FAILED:
            continue
        prepare_in_background(tool_executor, namespace, spec, background=True)
        preparing.add(namespace)
    return preparing


def ensure_namespace_ready_for_call(
    tool_executor: Any,
    namespace: str,
    spec: Any,
    *,
    cancellation_checker: Any = None,
) -> None:
    """Wait for ``namespace``'s real preparation phase before executing one of its tools.

    Returns immediately when the server is already connected or ready with no preparation
    in flight. Otherwise joins (or starts/retries) ``prepare_in_background`` and publishes
    the server's real current phase (``provision`` / ``launch`` / ``connect`` / ``retry``)
    as a foreground wait (``background=False``) for the calling session.
    """

    from clio_agent.gact.mcp_readiness import (  # noqa: PLC0415
        _publish_dependency_state,
        mcp_mount_retry_delays_s,
    )
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415
    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    def waiter_stopped() -> bool:
        return cancellation_requested() or bool(
            callable(cancellation_checker) and cancellation_checker()
        )

    def stopped_error() -> CancellationError:
        details = {"cause": "server_shutdown"} if preparation_stopping() else {}
        return CancellationError(f"Stopped while waiting for MCP server {namespace!r}", details)

    if waiter_stopped():
        raise stopped_error()
    key = (_fleet_key(tool_executor), namespace)
    with _lock:
        inflight = _inflight.get(key)
        has_inflight = inflight is not None and not inflight.done()
    row = mcp_prepare.preparation_state(namespace) or {}
    already_ready = (
        is_namespace_connected(tool_executor, namespace)
        if _supports_connection_check(tool_executor)
        else row.get("state") == mcp_prepare.READY
    )
    if not has_inflight and already_ready:
        return

    future = prepare_in_background(tool_executor, namespace, spec, background=False)
    max_attempts = len(mcp_mount_retry_delays_s()) + 1
    last_published: tuple[str, int] | None = None
    while not future.done() and not waiter_stopped():
        current = mcp_prepare.preparation_state(namespace) or {}
        phase = str(current.get("phase") or mcp_prepare.PHASE_PROVISION)
        attempt = int(current.get("attempt") or 1)
        if last_published != (phase, attempt):
            _publish_dependency_state(
                namespace,
                phase=phase,
                state="running",
                attempt=attempt,
                max_attempts=max_attempts,
                background=False,
            )
            last_published = (phase, attempt)
        concurrent.futures.wait([future], timeout=0.2)

    # Settle this session's progress even when it left another session's worker.
    exc = future.exception() if future.done() else stopped_error()
    if exc is not None:
        current = mcp_prepare.preparation_state(namespace) or {}
        cancelled = preparation_cancel_reason(exc)
        phase = str(current.get("phase") or mcp_prepare.PHASE_PROVISION)
        attempt = int(current.get("attempt") or 1)
        if cancelled and last_published is not None:
            phase, attempt = last_published
        _publish_dependency_state(
            namespace,
            phase=phase,
            state="unknown" if cancelled else "failed",
            attempt=attempt,
            max_attempts=max_attempts,
            reason=cancelled or failure_reason(namespace, exc),
            background=False,
        )
        raise exc
    if last_published is not None:
        _publish_dependency_state(
            namespace,
            phase=last_published[0],
            state="ready",
            attempt=last_published[1],
            max_attempts=max_attempts,
            background=False,
        )
    if waiter_stopped():  # Stop may have arrived in the same poll as a successful connection.
        raise stopped_error()


def has_definitions(tool_executor: Any, namespace: str) -> bool:
    """Whether ``tool_executor`` already offers tools of ``namespace``."""

    prefix = f"{namespace}_"
    lister = getattr(tool_executor, "to_dspy_tools", None)
    if not callable(lister):
        return False
    return any(str(getattr(tool, "name", "") or "").startswith(prefix) for tool in lister())


__all__ = [
    "adopt_cached_listing",
    "ensure_namespace_ready_for_call",
    "failure_reason",
    "has_definitions",
    "is_namespace_connected",
    "prepare_for_turn",
    "prepare_in_background",
    "schedule_for_turn",
]
