"""``subscriptions/listen`` -> listing-cache invalidation (SEP-2575, #1285 C1-S5 item 2).

The mcp SDK exposes the raw listen driver as a free function,
``mcp.client.subscriptions.listen(session, ...)`` -- a ``fastmcp.Client`` has
no ``.listen()`` wrapper of its own (verified: no ``def listen`` anywhere
under ``fastmcp/client/``), so :func:`watch_list_changed` drives the SDK
function directly against a connected client's ``.session``. One open
subscription watches a single namespace's server for
``notifications/tools/list_changed``; on each event it invalidates that
namespace's ``tools/listing_cache.py`` entry so the next boot/refresh
re-lists live instead of serving a listing that has gone stale for up to the
TTL.

**Verified library gap (#1285 C1-S5):** fastmcp's SERVER has NO
``subscriptions/listen`` support at all -- a repo-wide + venv-wide grep for
"Subscription"/"subscriptions/listen" under ``fastmcp/`` returns zero hits,
and a live probe against the exerciser confirms it: ``listen()`` raises
``-32601 Method not found``. Reconfirmed unchanged across the C1-S5 item-5
fastmcp b1->b5 bump (``test_exerciser_server_does_not_implement_subscriptions_listen``
is the regression lock). The raw mcp SDK's OWN high-level server
(``mcp.server.mcpserver.server.MCPServer``, a DIFFERENT class from
``fastmcp.FastMCP``) DOES wire ``on_subscriptions_listen`` -- so this is a
fastmcp-specific gap, not a protocol-wide one, and :func:`watch_list_changed`
is still the spec-correct client for any server that implements SEP-2575
properly. What DOES work against today's fastmcp servers (verified live):
fastmcp still emits ``notifications/tools/list_changed`` UNSOLICITED over the
plain connection (the legacy push style) even on a modern-era negotiation --
:func:`list_changed_message_handler` reacts to that instead, giving CLIO a
real, live-provable invalidation path against the fastmcp fleet TODAY while
:func:`watch_tools` covers spec-complete servers: an executor holds one such
stream per connected namespace and reopens it when it is lost, because at
2026-07-28 the SDK drops an unsolicited ``notifications/tools/list_changed``.
:func:`watch_list_changed` is the single-stream form, without reconnection.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

from clio_agent.runtime import trace

__all__ = [
    "PUSH_ONLY",
    "ListenUnsupported",
    "combined_message_handler",
    "list_changed_message_handler",
    "watch_list_changed",
    "watch_resource",
    "watch_tools",
]

#: :func:`watch_tools` result for a connection whose server cannot listen. Asking that
#: same connection again would only repeat the refusal.
PUSH_ONLY = "push_only"


class ListenUnsupported(RuntimeError):
    """Raised when the connected session cannot drive ``subscriptions/listen``.

    Typed wrapper around the SDK's own :class:`~mcp.client.subscriptions.ListenNotSupportedError`
    (a legacy-era connection) so callers never need to import the SDK exception
    to distinguish "this server can't do this" from a real failure.
    """


class _SessionHolder(Protocol):
    @property
    def session(self) -> Any: ...


async def watch_list_changed(
    client: _SessionHolder,
    namespace: str,
    *,
    on_change: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Watch ``client``'s connected server for tool-list changes until cancelled.

    Runs :func:`mcp.client.subscriptions.listen` with ``tools_list_changed=True``
    and, for every :class:`~mcp.shared.subscriptions.ToolsListChanged` event,
    invalidates ``namespace``'s cached listing
    (:func:`clio_agent.tools.listing_cache.invalidate_namespace`) and awaits
    ``on_change`` if given (e.g. a caller-supplied re-list trigger). Returns
    normally on the server's graceful close; intended to run as a background
    task a caller cancels on disconnect -- it does not itself reconnect or loop.

    Raises:
        ListenUnsupported: The connection predates 2026-07-28 (D1: "Optional
            feature, required shape" -- absence is a typed, expected outcome
            for a legacy-era or non-listen-capable server, never a silent no-op).
    """

    from mcp.client.subscriptions import (
        ListenNotSupportedError,
        SubscriptionLost,
        ToolsListChanged,
        listen,
    )
    from mcp.shared.exceptions import MCPError

    trace.event("TOOLS", "mcp_listen_start namespace=%s", namespace)
    try:
        async with listen(client.session, tools_list_changed=True) as subscription:
            async for event in subscription:
                if isinstance(event, ToolsListChanged):
                    _record_list_changed(namespace)
                    if on_change is not None:
                        await on_change()
    except ListenNotSupportedError as exc:
        trace.event(
            "TOOLS",
            "mcp_listen_unsupported namespace=%s version=%s",
            namespace,
            exc.negotiated_version,
        )
        raise ListenUnsupported(str(exc)) from exc
    except SubscriptionLost as exc:
        # The stream dropped without the server's graceful close -- typed and
        # surfaced (never silently swallowed); the caller decides whether/when
        # to re-listen (the SDK's own docstring: "re-listen and refetch").
        trace.event("TOOLS", "mcp_listen_lost namespace=%s reason=%s", namespace, exc)
        raise
    except MCPError as exc:
        # A server-side listen REJECTION (not a legacy-era mismatch) is a real,
        # typed failure worth naming -- never a silent watcher death.
        trace.event(
            "TOOLS",
            "mcp_listen_rejected namespace=%s code=%s message=%s",
            namespace,
            exc.code,
            exc.message,
        )
        raise
    finally:
        trace.event("TOOLS", "mcp_listen_end namespace=%s", namespace)


def list_changed_message_handler(namespace: str) -> Callable[[Any], Awaitable[None]]:
    """Build a ``message_handler`` that invalidates ``namespace`` on an unsolicited
    ``notifications/tools/list_changed`` (the path real fastmcp servers use today --
    see the module docstring). Pass the result as ``fastmcp.Client(message_handler=...)``
    or fold it into an existing dispatcher (e.g. CLIO's ``MessageMultiplexer``).

    Ignores every other message type -- a caller with other notifications to handle
    composes this alongside its own handler rather than this one growing a dispatch table.

    A notification stamped with a ``subscriptions/listen`` subscription id belongs to a
    stream this host opened (:func:`watch_tools`, :func:`watch_resource`), which reports
    it. The SDK still tees such frames to ``message_handler``, so this handler skips them
    and each change is reported once.
    """

    async def _handler(message: Any) -> None:
        from mcp_types import (
            PromptListChangedNotification,
            ResourceUpdatedNotification,
            ToolListChangedNotification,
        )

        if _from_listen_stream(message):
            return
        if isinstance(message, ToolListChangedNotification):
            _record_list_changed(namespace)
        elif isinstance(message, PromptListChangedNotification):
            from clio_agent.tools.mcp_prompts import mark_prompts_changed  # noqa: PLC0415

            mark_prompts_changed(namespace)
        elif isinstance(message, ResourceUpdatedNotification):
            # A server without ``subscriptions/listen`` (fastmcp today) pushes
            # resource updates unsolicited; see :func:`watch_resource`.
            from clio_agent.tools.mcp_resource_updates import resource_updated  # noqa: PLC0415

            resource_updated(namespace, str(message.params.uri))

    return _handler


def _from_listen_stream(message: Any) -> bool:
    from mcp.shared.subscriptions import SUBSCRIPTION_ID_META_KEY

    meta = getattr(getattr(message, "params", None), "meta", None)
    return isinstance(meta, Mapping) and meta.get(SUBSCRIPTION_ID_META_KEY) is not None


async def watch_resource(
    connect: Callable[[], Awaitable[_SessionHolder]],
    namespace: str,
    uri: str,
    *,
    catch_up: bool = False,
    retry_after: float = 1.0,
    max_retry_after: float = 30.0,
) -> None:
    """Watch one resource over ``subscriptions/listen`` until cancelled.

    Opens a listen stream with ``resource_subscriptions=[uri]`` on the client
    ``connect`` returns, and reports every ``ResourceUpdated`` event for it to
    :func:`clio_agent.tools.mcp_resource_updates.resource_updated` as ``uri`` (a
    reader reads the whole resource, so a sub-resource update reports the watched
    URI). A stream that is lost, times out or ends is opened again after a backoff
    on a fresh ``connect()``, and once re-acknowledged one update is reported, so the
    reader refetches whatever changed while it was gone. ``catch_up`` reports one on
    the first acknowledgement too, for a watch that replaces an earlier connection's.
    A connection closed on purpose ends the watch: the executor starts a new one on the
    namespace's next connection. A stdio server whose process exited is retried like a
    lost stream: ``connect()`` starts it again (:mod:`clio_agent.tools.server_exit`).

    A server that cannot listen (a connection before 2026-07-28, or a server that
    answers ``-32601``) ends the watch quietly. On an older protocol such a server
    sends ``notifications/resources/updated`` unsolicited, which
    :func:`list_changed_message_handler` reports instead. On a 2026-07-28 connection
    the SDK drops that notification, so a server there must serve listen for its
    updates to arrive. The 2025 per-resource subscribe request (removed in
    2026-07-28) is never sent.

    Raises:
        MCPError: The server rejected the listen request for another reason.
    """

    from anyio import BrokenResourceError, ClosedResourceError
    from mcp.client.subscriptions import ListenNotSupportedError, SubscriptionLost, listen
    from mcp.shared.exceptions import MCPError
    from mcp.shared.subscriptions import ResourceUpdated
    from mcp_types.jsonrpc import CONNECTION_CLOSED, METHOD_NOT_FOUND

    from clio_agent.tools.mcp_resource_updates import resource_updated  # noqa: PLC0415
    from clio_agent.tools.server_exit import server_exited  # noqa: PLC0415

    delay = retry_after
    resumed = catch_up
    while True:
        client = await connect()
        trace.event("TOOLS", "mcp_listen_resource_start namespace=%s uri=%s", namespace, uri)
        try:
            async with listen(client.session, resource_subscriptions=[uri]) as subscription:
                delay = retry_after
                if resumed:
                    resource_updated(namespace, uri, via="catch_up")
                async for event in subscription:
                    if isinstance(event, ResourceUpdated):
                        resource_updated(namespace, uri, via="listen")
        except ListenNotSupportedError as exc:
            trace.event(
                "TOOLS",
                "mcp_listen_resource_push namespace=%s uri=%s protocol=%s",
                namespace,
                uri,
                exc,
            )
            return
        except (BrokenResourceError, ClosedResourceError) as exc:
            trace.event(
                "TOOLS",
                "mcp_listen_resource_closed namespace=%s uri=%s reason=%r",
                namespace,
                uri,
                exc,
            )
            return
        except MCPError as exc:
            if exc.code == METHOD_NOT_FOUND:
                trace.event(
                    "TOOLS",
                    "mcp_listen_resource_push namespace=%s uri=%s refused=%s",
                    namespace,
                    uri,
                    exc,
                )
                return
            if exc.code == CONNECTION_CLOSED:
                if not server_exited(client):
                    trace.event(
                        "TOOLS", "mcp_listen_resource_closed namespace=%s uri=%s", namespace, uri
                    )
                    return
                # Its stdio process exited: the next connect() starts it again.
                trace.event(
                    "TOOLS", "mcp_listen_resource_server_exited namespace=%s uri=%s", namespace, uri
                )
            else:
                raise
        except (SubscriptionLost, TimeoutError) as exc:
            trace.event(
                "TOOLS",
                "mcp_listen_resource_lost namespace=%s uri=%s reason=%s",
                namespace,
                uri,
                exc,
            )
        resumed = True
        await asyncio.sleep(delay)
        delay = min(delay * 2, max_retry_after)


async def watch_tools(
    open_session: Callable[[], AbstractAsyncContextManager[_SessionHolder | None]],
    namespace: str,
    *,
    catch_up: bool = False,
    retry_after: float = 1.0,
    max_retry_after: float = 30.0,
) -> str | None:
    """Watch ``namespace``'s server for tool-list changes until cancelled.

    At 2026-07-28 a ``notifications/tools/list_changed`` reaches a client only on a
    ``subscriptions/listen`` stream opened with ``tools_list_changed``; the SDK drops a
    bare one. Each stream runs on the connection ``open_session`` yields, and every
    ``ToolsListChanged`` marks the namespace changed (:func:`_record_list_changed`),
    so an executor connected to it re-lists. A stream that is lost, times out or ends
    is opened again after a backoff; once re-acknowledged, one change is recorded so
    anything missed while it was gone is re-listed. ``catch_up`` records one on the
    first acknowledgement too, for a watch that replaces an earlier connection's.

    The watch ends quietly when ``open_session`` yields ``None``, when the server
    cannot listen (a connection before 2026-07-28, or ``-32601``: such a server
    pushes the notification unsolicited and :func:`list_changed_message_handler`
    records it), or when the connection is closed (its next connection starts a new
    watch).

    Raises:
        MCPError: The server rejected the listen request for another reason.
    """

    from anyio import BrokenResourceError, ClosedResourceError
    from mcp.client.subscriptions import ListenNotSupportedError, SubscriptionLost, listen
    from mcp.shared.exceptions import MCPError
    from mcp.shared.subscriptions import ToolsListChanged
    from mcp_types.jsonrpc import CONNECTION_CLOSED, METHOD_NOT_FOUND

    delay = retry_after
    resumed = catch_up
    while True:
        try:
            async with open_session() as client:
                if client is None:
                    return None
                trace.event("TOOLS", "mcp_listen_tools_start namespace=%s", namespace)
                async with listen(client.session, tools_list_changed=True) as subscription:
                    delay = retry_after
                    if resumed:
                        _record_list_changed(namespace)
                    async for event in subscription:
                        if isinstance(event, ToolsListChanged):
                            _record_list_changed(namespace)
        except ListenNotSupportedError:
            trace.event("TOOLS", "mcp_listen_tools_push namespace=%s", namespace)
            return PUSH_ONLY
        except (BrokenResourceError, ClosedResourceError) as exc:
            trace.event("TOOLS", "mcp_listen_tools_closed namespace=%s reason=%r", namespace, exc)
            return None
        except MCPError as exc:
            if exc.code == METHOD_NOT_FOUND:
                trace.event("TOOLS", "mcp_listen_tools_push namespace=%s", namespace)
                return PUSH_ONLY
            if exc.code == CONNECTION_CLOSED:
                trace.event("TOOLS", "mcp_listen_tools_closed namespace=%s", namespace)
                return None
            raise
        except (SubscriptionLost, TimeoutError) as exc:
            trace.event("TOOLS", "mcp_listen_tools_lost namespace=%s reason=%s", namespace, exc)
        resumed = True
        await asyncio.sleep(delay)
        delay = min(delay * 2, max_retry_after)


def _record_list_changed(namespace: str) -> None:
    """One ``tools/list_changed``: drop the stale cached listing and mark the change.

    The mark (:func:`clio_agent.tools.mcp_tools_changed.mark_tools_changed`) is what
    lets an executor that talked to this server re-list it over its own connection.
    """

    from clio_agent.tools import listing_cache
    from clio_agent.tools.mcp_tools_changed import mark_tools_changed

    listing_cache.invalidate_namespace(namespace, reason="list_changed")
    trace.event("TOOLS", "mcp_listen_tools_list_changed namespace=%s", namespace)
    mark_tools_changed(namespace)


def combined_message_handler(
    namespace: str,
    user_handler: Callable[[Any], Awaitable[None]] | None = None,
) -> Callable[[Any], Awaitable[None]]:
    """Compose :func:`list_changed_message_handler` with an optional caller handler.

    #1285 review round (MUST 1): ``make_mcp_client`` is the ONE production
    construction site for execution-path clients, so it is the choke point
    that must fold push-invalidation in -- before this, ``watch_list_changed``/
    ``list_changed_message_handler`` had ZERO production callers (only this
    module's own tests and the live-verification leg drove them), so a real
    server's unsolicited ``notifications/tools/list_changed`` never reached
    ``tools/listing_cache.py`` through any actual execution path -- the exact
    stale-definition class #1308 cost a live rerun.

    Both handlers fire, in order, for EVERY message that arrives -- the
    push-invalidation always runs first (it self-filters to
    ``ToolListChangedNotification`` and is otherwise a no-op), then a
    caller-supplied handler (e.g. a CLIO :class:`MessageMultiplexer` forwarding
    to a user-wired hook) still sees the message. Neither is ever silently
    dropped by installing the other.
    """

    invalidate = list_changed_message_handler(namespace)

    async def _handler(message: Any) -> None:
        await invalidate(message)
        if user_handler is not None:
            await user_handler(message)

    return _handler
