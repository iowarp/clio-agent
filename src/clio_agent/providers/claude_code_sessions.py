"""One ``ClaudeSDKClient`` per GACT session for ``claude_code`` (S2 Claude SDK tuning).

Owner module for the ``claude_code`` SDK transport's connection pool. Replaces
the pre-S2 design (one process-wide pool keyed by ``(model, cwd, thinking)``,
plus a SEPARATE per-``forward()``-scope-keyed connection for the #901 stateful
delta transport) with one invariant:

**B1.** The pool key is the GACT session id (the contextvar
:func:`_active_gact_session_id` reads, which ``claude_code_cancel`` already
keys cancellation on) — not a react-loop scope token. Since #948 every tier
is a REAL, distinct GACT session, so session-id keying already isolates every
concurrently-active agent (the old scope-keying's job) while ALSO satisfying
B1: the client survives a whole session's turns, not just one ``forward()``.
No active GACT session (off-turn/test/CLI) falls back to the empty-string key
— never individually cancellable, matching ``register_sdk_stream``'s contract.

**B14.** A cancel calls :meth:`_StreamClientEntry.request_interrupt`, sending
``interrupt()`` on the entry's owner loop. Per the installed 0.2.156 SDK's own
contract, an interrupted turn still yields a normal terminal ``ResultMessage``
and ``receive_response()`` completes cleanly, so the client is never
disconnected — the NEXT turn reuses it warm. The abort handle is registered
for the WHOLE call (before the connect region, not just the query lock): a
call still queued for a slot is abortable via its ``abandon`` event instead.

**B17.** Any ABNORMAL end (a transport error, a timed-out query, or a caller
abandoning the stream) marks the entry ``dead`` (F6b — never reconnected in
place). The next ``entry_for`` for that session evicts it and mints fresh —
typed and logged (``dead_client_replaced``), and the crash message carries
the dead client's stderr tail (:mod:`claude_code_stderr_ring`).

**B2.** :meth:`ClaudeStreamClientPool.precede_connect` mints a session's entry
and connects it in the BACKGROUND with its REAL resolved ``model``/``cwd``/
``thinking``/``system_prompt`` the moment a caller (session create, or first
resolution to a ``claude_code`` model) has them — before any turn asks for
the client. The entry is inserted into ``pool._entries`` immediately, so the
first real ``entry_for`` for that session just returns THIS entry (one
connect, not two); if config drifted between pre-connect and first turn, the
existing typed reconnect (below) reconciles it. A pre-connect failure is
logged (typed, ``precede_connect_failed``) and never raised — the entry is
left with no client, so the first turn's own ``entry_for``/``stream`` just
connects it cold, as if pre-connect had never run. Pre-connect NEVER blocks
its caller and NEVER competes unbounded for connect slots with a real turn:
:func:`~clio_agent.providers.claude_code_stream_bounds.max_precede_connects`
caps how many may be simultaneously pending. ``cwd`` is excluded from every
mismatch check in the reconcile path: B3/B5/B6/B9 disable every tool, setting and
hook that would resolve a path against it, but the CLI still tells the model its
working folder, so it is the session's workspace root
(:mod:`~clio_agent.providers.claude_code_cwd`), fixed for the session's life. A
reconcile needing only a different MODEL is free (``set_model``, B13).

**History (do not rebuild): #COPPER12 scope-keyed connections.** The prior
design gave every ACTIVE ``stateful_scope()`` its own connection since a
spawned child was not yet a first-class GACT session; #948 made every
declared child real, so session-id keying gives the same isolation without a
second bookkeeping layer. The kept conversation lives on the entry that holds it
(:mod:`~clio_agent.providers.claude_code_conversation`): one client holds one
conversation, so a dropped or replaced client takes its conversation with it and the
next kept call is a typed full send (``session_evicted``), never a delta to a fresh
subprocess with no memory of the dropped prefix.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import threading
import time
from collections.abc import AsyncGenerator
from typing import Any

from clio_agent.providers.claude_code_cancel import (
    register_sdk_stream,
    unregister_sdk_stream,
)
from clio_agent.providers.claude_code_clear import clear_conversation, side_key
from clio_agent.providers.claude_code_expiry import connect_while_working, relay_with_idle_bound
from clio_agent.providers.claude_code_idle_reaper import IdleSessionReaper
from clio_agent.providers.claude_code_multimodal import sdk_prompt
from clio_agent.providers.claude_code_options import (
    build_sdk_options,
    output_format_key,
    thinking_key,
)
from clio_agent.providers.claude_code_stderr_ring import StderrRing
from clio_agent.providers.claude_code_stream_bounds import (
    await_connect_slot,
    log_config_change_reconnect,
    log_dead_client_replaced,
    max_concurrent_claude_processes,
    reap_idle_session_entry,
    sweep_idle_session_entries,
)
from clio_agent.providers.claude_code_stream_bounds import (
    precede_connect as precede_connect_impl,
)
from clio_agent.providers.claude_code_transport_reasons import (
    TRANSPORT_FAILURE_REASONS,
    transport_failure_payload,
)
from clio_agent.runtime.stream_audit import stream_audit, stream_audit_enabled

logger = logging.getLogger(__name__)

__all__ = [
    "TRANSPORT_FAILURE_REASONS",
    "TRANSIENT_TRANSPORT_MARKER",
    "ClaudeStreamClientPool",
    "max_concurrent_claude_processes",
    "transient_transport_error_message",
    "transient_transport_error_types",
    "transport_failure_payload",
    "_STREAM_CLIENT_POOL",
    "_reset_sessions_for_tests",
]


# --------------------------------------------------------------------------- #
# Mid-stream transport-death translation (#891 live-crash fix).
# --------------------------------------------------------------------------- #
TRANSIENT_TRANSPORT_MARKER = "claude agent sdk transport failed mid-stream"


def transient_transport_error_types() -> tuple[type[BaseException], ...]:
    """SDK transport/process-death exception types (empty tuple if unavailable)."""
    try:
        from claude_agent_sdk import ClaudeSDKError  # noqa: PLC0415

        return (ClaudeSDKError,)
    except Exception:  # noqa: BLE001 - SDK missing / older / test fake module
        return ()


def transient_transport_error_message(
    model: str, exc: BaseException, *, call_index: int, stderr_tail: str = ""
) -> str:
    """Audit a mid-stream SDK transport death and return the transient message.

    B17: ``stderr_tail`` rides both the audit row and the returned message --
    a crash error carries the CLI's own last words, not just its exception text.
    """
    if stream_audit_enabled():
        stream_audit(
            "provider.transport_error",
            provider="claude_code_sdk",
            call_index=call_index,
            transport="sdk",
            model=model,
            stderr_tail=stderr_tail,
            **transport_failure_payload("send_failed", str(exc)[:300]),
        )
    message = f"{TRANSIENT_TRANSPORT_MARKER} (model={model}): {str(exc)[:300]}"
    if stderr_tail:
        message = f"{message}\nclaude CLI stderr:\n{stderr_tail}"
    return message


def _active_gact_session_id() -> str:
    """The GACT session that owns the current LM call, or ``""`` off-turn (#993)."""
    try:
        from clio_agent.gact.context import active_session_id  # noqa: PLC0415

        return active_session_id() or ""
    except Exception:  # noqa: BLE001 - context unavailable off-turn -> not cancellable
        return ""


# --------------------------------------------------------------------------- #
# One pooled ``ClaudeSDKClient`` per GACT session, hosted on a private
# daemon-thread event loop so it is independent of whichever loop the caller runs
# the LM call on.
# --------------------------------------------------------------------------- #
_STREAM_END = object()  # queue sentinel: the pump's message stream is exhausted


class _StreamClientEntry:
    """One pooled ``ClaudeSDKClient``, bound to a GACT session id (or unclaimed/pending pre-connect).

    Configuration is resolved lazily, per call, by :meth:`_ensure_client`: the
    FIRST call connects with whatever it asks for; a LATER call either reuses
    the connection as-is (identical config — the hot path), swaps the model
    live (B13, no reconnect), or reconnects once (``thinking``/``system_prompt``
    changed — neither can be applied to a live connection in this SDK).
    """

    def __init__(
        self,
        connect_slots: threading.Semaphore | None = None,
        reclaim_idle_slot: Any | None = None,
        on_idle: Any | None = None,
    ) -> None:
        self._on_idle = on_idle  # wakes the pool's IdleSessionReaper (timer reap)
        self._lock = threading.Lock()  # guards loop/thread construction
        self._loop: Any = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._disconnecting: Any = None  # the in-flight disconnect (owner loop), joinable
        self._connect_lock = asyncio.Lock()  # owner-loop bound (lazy, first await)
        self._query_lock = asyncio.Lock()  # owner-loop bound (lazy, first await)
        self._connect_slots = connect_slots
        self._reclaim_idle_slot = reclaim_idle_slot
        self._activity_lock = threading.Lock()
        self._in_flight = False
        self._idle_since = time.monotonic()
        # F6b: once popped by the pool (idle reap, dead-client replacement, or
        # the abnormal-termination backstop), refuse a LATE connect from a
        # caller still holding it from an earlier entry_for().
        self._dead = False
        self.stderr_ring = StderrRing()
        # Connected configuration (None until the first successful connect).
        self._model: str | None = None
        self._cwd: str | None = None
        self._thinking: dict[str, Any] | None = None
        self._thinking_key: str | None = None
        self._system_prompt: str | None = None
        self._output_format: dict[str, Any] | None = None
        self._output_format_key: str | None = None
        self._holds_history = False  # the connected CLI holds a conversation (/clear first)
        #: The kept conversation this client holds (``claude_code_conversation``), and a
        #: typed reason the next kept call must start over with.
        self.conversation: Any = None
        self.pending_reset: str | None = None

    @property
    def dead(self) -> bool:
        return self._dead

    def forget_conversation(self) -> None:
        """The client is gone or going: the conversation it held goes with it (typed)."""
        if self.conversation is not None:
            self.conversation = None
            self.pending_reset = "session_evicted"

    def _ensure_loop(self) -> None:
        with self._lock:
            if self._loop is not None:
                return
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever, name="claude-stream-loop", daemon=True
            )
            thread.start()
            self._loop, self._thread = loop, thread

    def _mark_busy(self) -> None:
        with self._activity_lock:
            self._in_flight = True

    def _mark_idle(self) -> None:
        with self._activity_lock:
            self._in_flight = False
            self._idle_since = time.monotonic()
        if self._on_idle is not None:
            self._on_idle()

    def idle_for(self) -> float | None:
        """Seconds since the last call finished (``None`` while one is in flight)."""
        with self._activity_lock:
            if self._in_flight:
                return None
            return time.monotonic() - self._idle_since

    async def _acquire_connect_slot(
        self, *, gact_session_id: str = "", abandon: "threading.Event | None" = None
    ) -> bool:
        if self._connect_slots is None:
            return True
        return await await_connect_slot(
            self._connect_slots,
            session_id=gact_session_id,
            reclaim_idle_slot=self._reclaim_idle_slot,
            abandon=abandon,
        )

    async def _connect_locked(
        self,
        on_construct: Any,
        *,
        gact_session_id: str,
        abandon: "threading.Event | None",
        model: str | None,
        cwd: str | None,
        thinking: dict[str, Any] | None,
        thinking_key_: str | None,
        system_prompt: str | None,
        output_format: dict[str, Any] | None = None,
        output_format_key_: str | None = None,
    ) -> None:
        """Connect a FRESH client (no prior one held). Caller holds ``_connect_lock``."""
        from claude_agent_sdk import ClaudeSDKClient  # noqa: PLC0415

        acquired = await self._acquire_connect_slot(
            gact_session_id=gact_session_id, abandon=abandon
        )
        if not acquired:
            from clio_agent.providers.claude_code_lifecycle import (  # noqa: PLC0415
                StreamAbandonedError,
            )

            raise StreamAbandonedError
        self.stderr_ring.clear()  # a fresh subprocess starts with an empty ring
        try:
            # ``model=None`` (an off-turn/bare connect) omits the field
            # entirely so the CLI's own default governs.
            options = build_sdk_options(
                model=model,
                cwd=cwd,
                stream=True,
                thinking=thinking,
                system_prompt=system_prompt,
                output_format=output_format,
                stderr=self.stderr_ring.append,
            )
            client = ClaudeSDKClient(options=options)
            on_construct()
            await connect_while_working(client)  # progress-bounded, typed (#1577)
        except BaseException:
            if self._connect_slots is not None:
                self._connect_slots.release()
            raise
        self._client = client
        self._holds_history = False  # a new CLI process starts empty
        self._model, self._cwd = model, cwd
        self._thinking, self._thinking_key = thinking, thinking_key_
        self._system_prompt = system_prompt
        self._output_format, self._output_format_key = output_format, output_format_key_

    async def _reconnect_locked(
        self,
        on_construct: Any,
        *,
        gact_session_id: str,
        abandon: "threading.Event | None",
        model: str | None,
        cwd: str | None,
        thinking: dict[str, Any] | None,
        thinking_key_: str | None,
        system_prompt: str | None,
        output_format: dict[str, Any] | None = None,
        output_format_key_: str | None = None,
    ) -> None:
        """Drop the current client and connect a new one with the new config (B13/B4)."""
        changed = [
            name
            for name, is_changed in (
                ("thinking", thinking_key_ != self._thinking_key),
                ("system_prompt", system_prompt != self._system_prompt),
                ("output_format", output_format_key_ != self._output_format_key),
            )
            if is_changed
        ]
        await self._areset_client()
        await self._connect_locked(
            on_construct,
            gact_session_id=gact_session_id,
            abandon=abandon,
            model=model,
            cwd=cwd,
            thinking=thinking,
            thinking_key_=thinking_key_,
            system_prompt=system_prompt,
            output_format=output_format,
            output_format_key_=output_format_key_,
        )
        log_config_change_reconnect(model, changed)

    async def _ensure_client(
        self,
        on_construct: Any,
        *,
        gact_session_id: str = "",
        abandon: "threading.Event | None" = None,
        model: str | None = None,
        cwd: str | None = None,
        thinking: dict[str, Any] | None = None,
        system_prompt: str | None = None,
        output_format: dict[str, Any] | None = None,
    ) -> Any:
        """Return a connected, correctly-configured client (connect/reconcile once).

        F6b: refuses (typed, retryable) when :attr:`_dead` — a lifecycle
        release popped this entry while a caller already held it from an
        earlier ``entry_for()``.
        """
        if self._dead:
            from clio_agent.providers.claude_code_lifecycle import (  # noqa: PLC0415
                dead_entry_error_message,
            )

            raise RuntimeError(dead_entry_error_message())
        thinking_key_ = thinking_key(thinking)
        output_format_key_ = output_format_key(output_format)
        system_prompt = system_prompt or None
        # Fast path: already connected and configured identically — every call
        # after the first on a settled session/model pays nothing here. ``cwd``
        # is NOT compared: it is a bare-model-transport no-op (no tools,
        # settings, or hooks ever resolve a relative path against it here), so
        # a differing ``cwd`` must never trigger a reconnect on its own.
        if (
            self._client is not None
            and self._thinking_key == thinking_key_
            and self._system_prompt == system_prompt
            and self._output_format_key == output_format_key_
            and self._model == model
        ):
            return self._client
        async with self._connect_lock:
            if self._dead:
                from clio_agent.providers.claude_code_lifecycle import (  # noqa: PLC0415
                    dead_entry_error_message,
                )

                raise RuntimeError(dead_entry_error_message())
            if self._client is None:
                await self._connect_locked(
                    on_construct,
                    gact_session_id=gact_session_id,
                    abandon=abandon,
                    model=model,
                    cwd=cwd,
                    thinking=thinking,
                    thinking_key_=thinking_key_,
                    system_prompt=system_prompt,
                    output_format=output_format,
                    output_format_key_=output_format_key_,
                )
            elif (
                self._thinking_key != thinking_key_
                or self._system_prompt != system_prompt
                or self._output_format_key != output_format_key_
            ):
                await self._reconnect_locked(
                    on_construct,
                    gact_session_id=gact_session_id,
                    abandon=abandon,
                    model=model,
                    cwd=cwd,
                    thinking=thinking,
                    thinking_key_=thinking_key_,
                    system_prompt=system_prompt,
                    output_format=output_format,
                    output_format_key_=output_format_key_,
                )
            elif model and self._model != model:
                from clio_agent.providers.claude_code_clear import set_claude_model  # noqa: PLC0415

                # B13: a model-only change on an existing, otherwise-identical
                # connection is a live control request — never a reconnect.
                await set_claude_model(
                    self._client, model, session_id=gact_session_id, abandon=abandon
                )
                self._model = model
            return self._client

    async def _areset_client(self) -> None:
        """Disconnect + drop the client (owner loop) so the next call reconnects.

        A reset that finds the client already dropped joins the disconnect in flight:
        ``close_*`` stop the owner loop once their reset returns, and stopping it under
        a running disconnect strands it, so its slot is never released and its CLI
        child is never reaped (live: four such resets held every connect slot).
        """
        client, self._client = self._client, None
        if client is not None:
            self.forget_conversation()
            self._disconnecting = asyncio.ensure_future(self._disconnect(client))
        if self._disconnecting is not None:
            await asyncio.shield(self._disconnecting)

    async def _disconnect(self, client: Any) -> None:
        from clio_agent.providers.claude_code_clear import disconnect_claude_client  # noqa: PLC0415

        try:
            await disconnect_claude_client(client)
        finally:
            if self._connect_slots is not None:
                self._connect_slots.release()

    async def _ainterrupt(self) -> None:
        """B14: send the SDK interrupt control request (never disconnects)."""
        from clio_agent.providers.claude_code_clear import interrupt_claude_client  # noqa: PLC0415

        if self._client is not None:
            await interrupt_claude_client(self._client)

    async def _mark_dead_and_reset(self) -> None:
        """B17: burn this entry (F6b) and disconnect — the pool replaces it next use."""
        self._dead = True
        await self._areset_client()

    def request_interrupt(self, abandon: "threading.Event") -> None:
        """The cancel-registry abort callback for one call (B14, cross-thread, sync)."""
        abandon.set()
        if self._client is not None and self._loop is not None:
            with contextlib.suppress(RuntimeError):
                asyncio.run_coroutine_threadsafe(self._ainterrupt(), self._loop)

    async def stream(
        self,
        *,
        payload: str,
        native_blocks: list[dict[str, Any]],
        session_id: str,
        idle_timeout: float | None,
        on_construct: Any,
        model: str | None = None,
        cwd: str | None = None,
        thinking: dict[str, Any] | None = None,
        system_prompt: str | None = None,
        output_format: dict[str, Any] | None = None,
        fresh: bool = False,
        on_silence: Any = None,
    ) -> AsyncGenerator[Any, None]:
        """Yield SDK messages for one ``query`` on the pooled client (cross-loop).

        ``fresh``: the payload is a whole conversation, so a client already holding one
        is cleared first (:mod:`~clio_agent.providers.claude_code_clear`).
        ``on_silence``: the stall decision (:func:`.claude_code_expiry.relay_with_idle_bound`);
        it runs on the owner loop's thread.
        """
        if self._dead:
            from clio_agent.providers.claude_code_lifecycle import (  # noqa: PLC0415
                dead_entry_error_message,
            )

            raise RuntimeError(dead_entry_error_message())
        self._ensure_loop()
        self._mark_busy()
        from clio_agent.providers.stream_queue import AsyncStreamQueue, StreamProducer

        chunks: AsyncStreamQueue[tuple[Any, Any]] = AsyncStreamQueue()
        # Captured in the CALLER's context -- the owner-loop pump has no access
        # to either contextvar once scheduled cross-thread (#993 / #901).
        gact_sid = _active_gact_session_id()
        abandon = threading.Event()
        # B14: registered for the WHOLE call, not just while the query lock is
        # held, so a cancel arriving before this call ever sends a query still
        # stops it (via `abandon`) instead of racing in unseen.
        handle = register_sdk_stream(gact_sid, lambda: self.request_interrupt(abandon))

        async def _pump() -> None:
            clean = False
            try:
                client = await self._ensure_client(
                    on_construct,
                    gact_session_id=gact_sid,
                    abandon=abandon,
                    model=model,
                    cwd=cwd,
                    thinking=thinking,
                    system_prompt=system_prompt,
                    output_format=output_format,
                )
                async with self._query_lock:
                    if fresh and self._holds_history:
                        await clear_conversation(client, session_id, abandon=abandon)
                    self._holds_history = True
                    query_input: Any = (
                        sdk_prompt(payload, native_blocks) if native_blocks else payload
                    )
                    await relay_with_idle_bound(
                        client,
                        query_input,
                        session_id=session_id,
                        idle_s=idle_timeout,
                        put=lambda msg: chunks.put(("msg", msg)),
                        on_silence=on_silence,
                        stop=abandon.is_set,
                    )
                clean = True
            except BaseException as exc:  # noqa: BLE001 - surfaced onto the caller loop
                chunks.put(("exc", exc))
            finally:
                unregister_sdk_stream(handle)
                # END queued BEFORE any reset below — the caller blocks in an
                # UNBOUNDED chunks.get() on a worker thread; a cross-thread
                # lifecycle release stopping this owner loop out from under the
                # reset's await must never strand that worker (#1305 F2).
                chunks.put((_STREAM_END, None))
                if not clean:
                    await self._mark_dead_and_reset()

        fut = StreamProducer(self._loop, _pump)
        kind: Any = None
        try:
            while True:
                kind, val = await fut.receive(chunks.get())
                if kind is _STREAM_END:
                    break
                if kind == "exc":
                    raise val
                yield val
        finally:
            from clio_agent.providers.phase_bounds import (  # noqa: PLC0415
                kill_owned_client_process_tree,
                teardown_timeout_s,
            )

            # Only a caller that ABANDONS the stream (leaves before `_pump` sent END or its
            # error) asks for a reset: otherwise `_pump`'s own teardown decides, once. Never
            # cancel `fut` outright (it could land inside a disconnect mid-flight).
            if kind is not _STREAM_END and kind != "exc" and not fut.done():
                abandon.set()
                self._dead = True
                self.forget_conversation()
                if self._loop is not None:
                    with contextlib.suppress(RuntimeError):
                        asyncio.run_coroutine_threadsafe(self._mark_dead_and_reset(), self._loop)
            if not await fut.retire(timeout=teardown_timeout_s()):
                abandon.set()
                self._dead = True
                self.forget_conversation()
                kill_owned_client_process_tree(
                    self._client, provider_id="claude_code", session_id=gact_sid
                )
            self._mark_idle()

    def close_blocking(self) -> None:
        """Disconnect the client and stop the loop-thread (atexit / test reset)."""
        from clio_agent.providers.phase_bounds import teardown_timeout_s  # noqa: PLC0415

        with self._lock:
            loop, self._loop, self._thread = self._loop, None, None
        if loop is None:
            return
        try:
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(self._areset_client(), loop).result(
                    timeout=teardown_timeout_s()
                )
        except Exception:  # noqa: BLE001 - teardown must never raise
            logger.warning(
                "claude stream client entry teardown failed reason=teardown_failed", exc_info=True
            )
        finally:
            loop.call_soon_threadsafe(loop.stop)

    def close_nonblocking(self) -> None:
        """Disconnect the client and stop the loop-thread WITHOUT blocking the caller."""
        with self._lock:
            loop, self._loop, self._thread = self._loop, None, None
        if loop is None or not loop.is_running():
            return
        fut = asyncio.run_coroutine_threadsafe(self._areset_client(), loop)
        fut.add_done_callback(lambda _f: loop.call_soon_threadsafe(loop.stop))


class ClaudeStreamClientPool:
    """Process-wide pool of persistent streaming clients, keyed by GACT session id.

    :meth:`precede_connect` (B2) lets a caller with a session's REAL resolved
    config mint and background-connect that session's own entry before any
    turn asks for it — see the module docstring for the full contract.
    """

    def __init__(self, *, max_concurrent: int | None = None, reap_on_timer: bool = True) -> None:
        # Timer-driven idle reap (claude_code_idle_reaper): memory returns to
        # baseline once load stops, not only when another session connects.
        self._reaper = IdleSessionReaper(self) if reap_on_timer else None
        self._entries: dict[str, _StreamClientEntry] = {}
        self._precede_pending: set[str] = set()
        self._guard = threading.Lock()
        self._construct_count = 0
        n = max_concurrent if max_concurrent is not None else max_concurrent_claude_processes()
        self._connect_slots = threading.Semaphore(n)

    def entry_for(self, *, session_id: str, gact_session_id: str = "") -> _StreamClientEntry:
        """Return (creating/claiming/replacing as needed) the entry for ``session_id``.

        ``session_id`` IS the pool key (B1) — the GACT session id; empty is
        the shared off-turn fallback. ``gact_session_id`` defaults to it.
        :meth:`_StreamClientEntry._ensure_client` does the real reconcile/
        connect against whatever this entry already has, be it nothing
        (fresh mint), a session's own pre-connected entry
        (:meth:`precede_connect`), or a live connection from an earlier turn.
        """
        key = session_id or ""
        for evicted_key, evicted_entry in sweep_idle_session_entries(self):
            reap_idle_session_entry(evicted_key, evicted_entry)
        replaced_dead_entry = False
        with self._guard:
            self._precede_pending.discard(key)
            entry = self._entries.get(key)
            dead_reason = ""
            if entry is not None and entry.dead:
                del self._entries[key]
                dead_reason = entry.pending_reset or "session_evicted"
                entry = None
                replaced_dead_entry = True
            if entry is None:
                entry = self.new_entry()
                # The dead client took its conversation with it; its typed reason
                # (provider_error after a failed query) carries over.
                entry.pending_reset = dead_reason or None
                self._entries[key] = entry
        self.wake_reaper()
        if replaced_dead_entry:
            log_dead_client_replaced(key)
        return entry

    def precede_connect(
        self,
        *,
        session_id: str,
        model: str | None = None,
        cwd: str | None = None,
        thinking: dict[str, Any] | None = None,
        system_prompt: str | None = None,
    ) -> None:
        """B2: background-connect ``session_id``'s own entry with its REAL config.

        Thin delegator -- see :func:`~clio_agent.providers.claude_code_stream_bounds
        .precede_connect` (this module's owner-split sibling) for the full
        contract: fire-and-forget, capped, and a failure never reaches the
        caller or the session's first real turn.
        """
        precede_connect_impl(
            self,
            session_id=session_id,
            model=model,
            cwd=cwd,
            thinking=thinking,
            system_prompt=system_prompt,
        )

    def new_entry(self) -> _StreamClientEntry:
        """Mint an unconnected entry wired to this pool's slots and reaper."""
        return _StreamClientEntry(
            connect_slots=self._connect_slots,
            reclaim_idle_slot=self._reclaim_idle_for_slot,
            on_idle=self.wake_reaper,
        )

    def wake_reaper(self) -> None:
        """Tell the idle reaper a new idle deadline may exist (no-op when disabled)."""
        if self._reaper is not None:
            self._reaper.wake()

    def _reclaim_idle_for_slot(self) -> int:
        """Reap idle session entries when a connect is queued behind the cap.

        Sessions without a running turn give up their connection first; only when none
        is idle does a session between two model calls of its turn lose its own.
        """
        evicted = sweep_idle_session_entries(self, ttl_s=0.0) or sweep_idle_session_entries(
            self, ttl_s=0.0, include_active=True
        )
        for key, entry in evicted:
            reap_idle_session_entry(key, entry)
        return len(evicted)

    def release_all_nonblocking(self) -> int:
        """Close and drop every pooled Claude CLI client without blocking the caller."""
        with self._guard:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            with contextlib.suppress(Exception):
                entry.close_nonblocking()
        return len(entries)

    def release(self, session_id: str) -> None:
        """Close and drop the entry keyed to ``session_id`` (session-end teardown).

        BLOCKS (``close_blocking``, up to 15s) — callers must run this off the
        server's own event loop. See :meth:`release_session_resources` for the
        non-blocking abnormal-path backstop.
        """
        if not session_id:
            return
        with self._guard:
            entries = [self._entries.pop(k, None) for k in (session_id, side_key(session_id))]
        for entry in filter(None, entries):
            with contextlib.suppress(Exception):
                entry.close_blocking()

    def release_session_resources(self, session_id: str) -> None:
        """Provider-agnostic per-session release (#1305) — the non-blocking,
        ABNORMAL-termination backstop. Delegates to
        :mod:`clio_agent.providers.claude_code_lifecycle` (runs on the server's
        own event loop; must never block or evict an in-flight entry).
        """
        from clio_agent.providers.claude_code_lifecycle import (  # noqa: PLC0415
            release_session_resources_nonblocking,
        )

        release_session_resources_nonblocking(self, session_id)

    def bump_construct(self) -> None:
        """Increment the connect counter (called once per real client connect)."""
        with self._guard:
            self._construct_count += 1

    @property
    def construction_count(self) -> int:
        with self._guard:
            return self._construct_count

    def close_blocking(self) -> None:
        """Stop the idle reaper, then disconnect every pooled client and its loop-thread."""
        if self._reaper is not None:
            self._reaper.stop()
        with self._guard:
            entries = list(self._entries.values())
            self._entries.clear()
            self._precede_pending.clear()
        for entry in entries:
            entry.close_blocking()

    def reset_for_tests(self) -> None:
        """Tear down pooled clients + counter IN PLACE (never rebind the singleton)."""
        self.close_blocking()
        with self._guard:
            self._construct_count = 0


_STREAM_CLIENT_POOL = ClaudeStreamClientPool()
atexit.register(_STREAM_CLIENT_POOL.close_blocking)

# #1305 generic per-subagent lifecycle seam: a child task's terminal status
# releases its own session's connection deterministically (the primary path;
# the idle-TTL sweep is the backstop for anything that races or never runs).
from clio_agent.providers.session_lifecycle import (  # noqa: E402
    register_session_lifecycle_provider as _register_session_lifecycle,
)

_register_session_lifecycle(_STREAM_CLIENT_POOL.release_session_resources)


def _reset_sessions_for_tests() -> None:
    """Drop all pooled streaming-client state (test isolation).

    Mutates the singleton IN PLACE so importers that bound it by value
    (``claude_code_engine``) keep pointing at the reset object.
    """
    _STREAM_CLIENT_POOL.reset_for_tests()
