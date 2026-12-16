"""Session-scoped ACP worker supervisor bridging ACP agents to GACT stores and EventBus."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.acp import (
    bridge_mcp,
    engine_model,
    prompt_queue,
    steering,
    turn_ledger,
    worker,
)
from clio_agent.gact.acp import types as acp_types
from clio_agent.gact.acp.locks import cleanup_lock, run_lock
from clio_agent.gact.acp.types import AcpError, AcpSteerResult, AuthMode
from clio_agent.gact.acp.worker import AcpWorkerHandle
from clio_agent.gact.code_git import threads
from clio_agent.gact.runtime.turn_cancellation_info import turn_cancelled_by_shutdown
from clio_agent.runtime.fresh_loop import run_in_new_loop

logger = logging.getLogger(__name__)
_STEER_WINDOW_S = 0.5
_CANCEL_GRACE_S = 10.0
_EVICT_TIMEOUT_S = 10.0
_ACTIVE_ON_DELETE = "Stop the running turn before deleting the thread"


def _reason(exc: Exception) -> str:
    return getattr(exc, "reason", "") or type(exc).__name__


class AcpSupervisor:
    """Lifecycle manager for ACP coding workers backed by GACT stores."""

    def __init__(
        self,
        app: Any,
        *,
        instance_home: Path | None = None,
        confine: bool = True,
        enable_bridge_mcp: bool = True,
    ) -> None:
        self.app, self._confine, self._enable_bridge_mcp = app, confine, enable_bridge_mcp
        self.instance_home = worker.resolve_instance_home(app, instance_home)
        self.lock_dir = self.instance_home / "acp" / "locks"
        self._workers: dict[str, AcpWorkerHandle] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._retiring: set[str] = set()
        self._starting: dict[str, asyncio.Task[AcpWorkerHandle]] = {}
        self._early_steers: dict[str, list[tuple[str, str]]] = {}
        self._stopping = False

    def is_active(self, session_id: str) -> bool:
        handle = self._workers.get(session_id)
        return session_id in self._starting or (handle is not None and handle.active)

    def note(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        """Publish a ``code.*`` frame and keep it in the thread's timeline."""
        turn_ledger.publish_code_event(self.app, session_id, event_type, payload)
        if (handle := self._workers.get(session_id)) is None:
            return
        if handle.turn is not None:
            handle.turn.acc.record(event_type, payload)
        else:
            handle.notes.append({"type": event_type, "payload": dict(payload)})

    async def start_or_resume(
        self,
        session_id: str,
        *,
        engine_id: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        auth_mode: AuthMode | None = None,
        checkpoint: str | None = None,
    ) -> AcpWorkerHandle:
        """Spawn or reuse an ACP worker for ``session_id`` and initialize/load its ACP session."""
        session = turn_ledger.require_session(self.app, session_id)
        await threads.recover_pending(self.app, session)
        if checkpoint is not None:
            await self._close_handle(session_id)
        plan = worker.resolve_launch(
            self.app, session, engine_id, provider_id, model_id, auth_mode, checkpoint=checkpoint
        )
        if (existing := self._workers.get(session_id)) is not None and existing.running:
            cur = (
                existing.engine_spec.id,
                existing.auth_mode,
                existing.provider_id,
                existing.model_id,
            )
            if cur == (plan.status.spec.id, plan.auth_mode, *plan.route) or existing.active:
                if not existing.active and existing.pending_options:
                    pending = dict(existing.pending_options)
                    existing.pending_options.clear()
                    await engine_model.apply_engine_settings(
                        self.app, existing, pending, include_route=False
                    )
                    turn_ledger.persist_worker_metadata(self.app, existing, plan.meta)
                return existing
        if existing is not None:
            await self._close_handle(session_id)
        handle, facts, resumed = await worker.launch_worker(
            self.app,
            self.instance_home,
            session,
            plan,
            self.note,
            confine=self._confine,
            enable_bridge_mcp=self._enable_bridge_mcp,
            preparing_rewind=checkpoint is not None,
        )
        self._workers[session_id] = handle
        if checkpoint is not None:
            await self._close_handle(session_id)
            return handle
        turn_ledger.persist_worker_metadata(self.app, handle, plan.meta)
        payload = {
            "engine_id": plan.status.spec.id,
            "acp_session_id": handle.acp_session_id,
            "resumed": resumed,
            "replayed_updates": handle.replayed_updates,
            "steering": handle.steer_style or "none",
            **({"replayed_images": len(handle.replayed_images)} if handle.replayed_images else {}),
            **({"model_facts": facts} if facts is not None else {}),
            **({"engine_switched_from": plan.switched} if plan.switched else {}),
        }
        turn_ledger.publish_code_event(self.app, session_id, "code.worker.started", payload)
        return handle

    async def reconcile_sessions(self, session_id: str) -> dict[str, Any]:
        """Reconcile the thread's engine ``session/list`` against CLIO's held Code threads."""
        return await worker.reconcile_sessions(self.app, self._workers.get(session_id), session_id)

    async def run_turn(
        self,
        session_id: str,
        prompt: str,
        *,
        origin: str = "prompt",
        images: tuple[dict[str, Any], ...] = (),
        **route: Any,
    ) -> acp_types.AcpTurnResult:
        """Run one ACP prompt turn, then every turn its steers became, under the session lock."""
        return await self._run_claimed(
            self._claim(session_id), session_id, prompt, origin, images, **route
        )

    def start_turn(
        self, session_id: str, prompt: str, *, images: tuple[dict[str, Any], ...] = (), **route: Any
    ) -> asyncio.Task[acp_types.AcpTurnResult]:
        """Claim the thread now, then run the turn as a background task."""
        held = self._claim(session_id)
        task = self._spawn(self._run_claimed(held, session_id, prompt, "prompt", images, **route))
        task.add_done_callback(lambda _task: held.close())
        return task

    def _interactive_open(self, session_id: str) -> bool:
        owner = getattr(getattr(self.app, "state", None), "code_interactive", None)
        return bool(owner is not None and owner.is_open(session_id))

    def _claim(self, session_id: str) -> contextlib.ExitStack:
        try:
            if session_id in self._retiring:
                raise AcpError("this Code thread is being deleted", reason="code_session_retiring")
            if self._interactive_open(session_id):
                raise AcpError(
                    "This Code thread is open in an interactive terminal; close it before running a turn.",
                    reason="code_interactive_open",
                    session_id=session_id,
                )
            turn_ledger.require_session(self.app, session_id)
            held = contextlib.ExitStack()
            held.enter_context(run_lock(self.lock_dir, session_id))
            return held
        except Exception as exc:
            self._refused(session_id, exc)
            raise

    async def _run_claimed(
        self,
        held: contextlib.ExitStack,
        session_id: str,
        prompt: str,
        origin: str,
        images: tuple[dict[str, Any], ...] = (),
        **route: Any,
    ) -> acp_types.AcpTurnResult:
        started = False
        try:
            with held:
                start = self._starting[session_id] = asyncio.ensure_future(
                    self.start_or_resume(session_id, **route)
                )
                try:
                    handle = await start
                except asyncio.CancelledError:
                    if (cur := asyncio.current_task()) is not None and cur.cancelling():
                        raise
                    return await self._stopped_starting(session_id, prompt, origin)
                except Exception as exc:
                    if self._stopping or turn_cancelled_by_shutdown(self.app):
                        return await self._stopped_starting(session_id, prompt, origin)
                    await self._keep_refusal(session_id, prompt, origin, exc)
                    self._fail_early_steers(session_id, exc)
                    raise
                finally:
                    self._starting.pop(session_id, None)
                if handle.steer_style == steering.STYLE_NONE:
                    self._fail_early_steers(
                        session_id,
                        AcpError(
                            f"engine {handle.engine_spec.id!r} does not advertise steering",
                            reason="steer_unsupported",
                        ),
                    )
                if items := self._early_steers.pop(session_id, ()):

                    async def deliver(batch: list[tuple[str, str]] = items) -> None:
                        for text, iid in batch:
                            try:
                                sent = await self._send_steer(
                                    session_id, text, announce=False, input_id=iid
                                )
                            except AcpError as exc:
                                sent = AcpSteerResult(
                                    False, "", str(exc), reason=exc.reason, input_id=iid
                                )
                            if not sent.accepted:
                                steering.note_steer_failed(
                                    self.app, session_id, text, sent.reason, sent.detail, iid
                                )

                    self._spawn(deliver())
                started = True
                worker.cancel_idle_timer(handle)
                handle.busy, handle.user_cancelled = True, False
                cancels = self._turn_cancels()
                turn_cancel = cancels[session_id] = threading.Event()
                try:
                    result = await self._prompt(handle, prompt, origin, images)
                    await steering.drain(handle, lambda text: self._prompt(handle, text, "steer"))
                finally:
                    handle.busy = False
                    if cancels.get(session_id) is turn_cancel:
                        cancels.pop(session_id, None)
                    await self._settle(handle)
                return result
        except Exception as exc:
            if not started:
                self._refused(session_id, exc)
            raise
        finally:
            if started and not (self._stopping or turn_cancelled_by_shutdown(self.app)):
                self._spawn(prompt_queue.promote_next(self.app, session_id))

    def _turn_cancels(self) -> dict[str, threading.Event]:
        if not isinstance(events := getattr(self.app.state, "cancel_events", None), dict):
            events = self.app.state.cancel_events = {}
        return events

    def _refused(self, session_id: str, exc: Exception) -> None:
        logger.warning(
            "code_turn_refused session_id=%s reason=%s error=%s", session_id, _reason(exc), exc
        )
        turn_ledger.publish_code_event(
            self.app,
            session_id,
            "code.turn.refused",
            reason=_reason(exc),
            error=str(exc),
            details=getattr(exc, "details", None) or {},
        )

    async def _keep_refusal(
        self, session_id: str, prompt: str, origin: str, exc: Exception, *, stopped: bool = False
    ) -> None:
        frame = (
            {"reason": exc.reason}
            if stopped and isinstance(exc, AcpError)
            else {
                "reason": _reason(exc),
                "error": str(exc),
                "details": getattr(exc, "details", None) or {},
            }
        )
        try:
            await turn_ledger.record_unopened_turn(
                self.app, session_id, prompt, frame, origin=origin, stopped=stopped
            )
        except (OSError, KeyError, ValueError) as err:
            logger.warning(
                "code_turn_refusal_not_kept session_id=%s reason=%s error=%s",
                session_id,
                _reason(exc),
                err,
            )

    async def _stopped_starting(
        self, session_id: str, prompt: str, origin: str
    ) -> acp_types.AcpTurnResult:
        msg, reason = (
            ("The server stopped before the engine started", "server_shutdown")
            if self._stopping or turn_cancelled_by_shutdown(self.app)
            else ("Stopped before the engine started", "turn_cancelled")
        )
        stop = AcpError(msg, reason=reason)
        turn_ledger.publish_code_event(self.app, session_id, "code.turn.cancelled", reason=reason)
        await self._keep_refusal(session_id, prompt, origin, stop, stopped=True)
        self._fail_early_steers(session_id, stop)
        return acp_types.AcpTurnResult(session_id, "", "cancelled", "", error=msg, reason=reason)

    async def _prompt(
        self, handle: AcpWorkerHandle, text: str, origin: str, images: tuple[dict, ...] = ()
    ) -> acp_types.AcpTurnResult:
        assert handle.client is not None
        opening = handle.opening = asyncio.Event()
        try:
            turn = await turn_ledger.open_turn(self.app, handle, text, origin=origin, images=images)
        finally:
            handle.opening = None
            opening.set()
        # Stop can arrive during the ledger write, before the engine has a request to cancel.
        if handle.user_cancelled:
            return await turn_ledger.finish_turn(self.app, handle, turn, None, None, cancelled=True)
        turn.req_id = handle.client.reserve_id()
        handle.turn = turn
        prompt: list[dict[str, Any]] = [{"type": "text", "text": text}, *images]
        params = {
            "sessionId": handle.acp_session_id,
            "prompt": prompt,
        }
        response, error = None, None
        try:
            session = turn_ledger.require_session(self.app, handle.session_id)
            with threads.rewind_prompt(self.app.state.sessions, session, prompt):
                response = await handle.client.request(
                    "session/prompt", params, timeout=None, req_id=turn.req_id
                )
        except asyncio.CancelledError:
            if turn.result is None:
                steering.abandon_steers(self.app, handle, None, turn)
                await turn_ledger.finish_turn(self.app, handle, turn, None, None, cancelled=True)
            raise
        except AcpError as exc:
            error = exc
        finally:
            if handle.turn is turn:
                handle.turn = None
        if error is not None and handle.stop_forced:
            error = AcpError(
                "The engine did not stop when asked, so CLIO stopped it",
                reason="engine_stop_forced",
            )
        if error is not None and not handle.running and turn.result is None:
            steering.abandon_steers(self.app, handle, error, turn)
        cancelled = handle.user_cancelled and (error is None or handle.stop_forced)
        result = turn.result or await turn_ledger.finish_turn(
            self.app, handle, turn, response, error, cancelled=cancelled
        )
        if error is not None and not handle.stop_forced:
            raise error
        return result

    async def _settle(self, handle: AcpWorkerHandle) -> None:
        if handle.running:
            worker.arm_idle_timer(handle, self.release_idle)
            return
        code = await handle.client.exit_code() if handle.client is not None else None
        reason = (
            "engine_stop_forced"
            if handle.stop_forced
            else "server_shutdown"
            if turn_cancelled_by_shutdown(self.app)
            else "process_exited"
        )
        exited = AcpError(f"ACP process exited (code={code})", reason=reason)
        worker.cancel_waits(handle, reason if reason == "server_shutdown" else "engine_exited")
        await steering.fail_open_turn(self.app, handle, exited)
        turn_ledger.publish_code_event(
            self.app,
            handle.session_id,
            "code.worker.exited",
            reason=reason,
            exit_code=code,
            engine_id=handle.engine_spec.id,
        )
        if self._workers.get(handle.session_id) is handle:
            await self._close_handle(handle.session_id)

    async def steer(self, session_id: str, text: str, *, input_id: str = "") -> AcpSteerResult:
        """Deliver ``text`` into the running turn, or run it as a turn when none is running."""
        if self._interactive_open(session_id):
            raise AcpError(
                "This Code thread is open in an interactive terminal; close it before steering.",
                reason="code_interactive_open",
                session_id=session_id,
            )
        if session_id in self._starting:
            self._early_steers.setdefault(session_id, []).append((text, input_id))
            return self._steered(session_id, text, "queued", input_id=input_id)
        return await self._send_steer(session_id, text, input_id=input_id)

    async def _send_steer(
        self, session_id: str, text: str, *, announce: bool = True, input_id: str = ""
    ) -> AcpSteerResult:
        handle = self._workers.get(session_id)
        if handle is None or not handle.running or not handle.busy:
            self._spawn(self._steer_turn(session_id, text, input_id))
            return self._steered(session_id, text, "new_turn", announce=announce, input_id=input_id)
        if handle.steer_style == steering.STYLE_NONE:
            msg = f"engine {handle.engine_spec.id!r} does not advertise mid-turn steering"
            return AcpSteerResult(
                False, "unsupported", msg, reason="steer_unsupported", input_id=input_id
            )
        if handle.opening is not None:
            await handle.opening.wait()
        if handle.user_cancelled:
            return AcpSteerResult(
                False, "failed", "The turn was stopped", reason="turn_cancelled", input_id=input_id
            )
        if handle.turn is None:
            handle.resend.append(text)
            return self._steered(session_id, text, "queued", announce=announce, input_id=input_id)
        sent = await steering.deliver_steer(handle, text, _STEER_WINDOW_S, input_id=input_id)
        if not sent.accepted:
            return sent
        return self._steered(
            session_id,
            text,
            sent.delivery,
            announce=announce,
            steer=sent.steer_id,
            input_id=sent.input_id,
        )

    def _steered(
        self,
        session_id: str,
        text: str,
        delivery: str,
        *,
        announce: bool = True,
        steer: Any = None,
        input_id: str = "",
    ) -> AcpSteerResult:
        if announce:
            frame = {
                "text": text,
                "delivery": delivery,
                "steer_id": steer,
                **({"input_id": input_id} if input_id else {}),
            }
            turn_ledger.publish_code_event(self.app, session_id, "code.turn.steered", frame)
        return AcpSteerResult(True, delivery, steer_id=steer, input_id=input_id)

    def _spawn(self, work: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _fail_early_steers(self, session_id: str, exc: Exception) -> None:
        for text, iid in self._early_steers.pop(session_id, ()):
            steering.note_steer_failed(self.app, session_id, text, _reason(exc), str(exc), iid)

    async def _steer_turn(self, session_id: str, text: str, input_id: str = "") -> None:
        try:
            await self.run_turn(session_id, text, origin="steer")
        except AcpError as exc:
            steering.note_steer_failed(self.app, session_id, text, exc.reason, str(exc), input_id)

    async def cancel(self, session_id: str) -> bool:
        """Cancel the active ACP turn, its queued steers and its open approval/question waits."""
        if (starting := self._starting.get(session_id)) is not None and not starting.done():
            if not starting.cancelling():
                starting.cancel()
            return True
        handle = self._workers.get(session_id)
        if handle is None or not handle.running or handle.client is None or not handle.active:
            return False
        repeated, handle.user_cancelled = handle.user_cancelled, True
        handle.resend.clear()
        asks = worker.cancel_waits(handle, "turn_cancelled")
        if (turn_cancel := self._turn_cancels().get(session_id)) is not None:
            turn_cancel.set()
        if handle.turn is not None and handle.turn.req_id is not None:
            await handle.client.cancel_request(handle.turn.req_id)
        await handle.client.notify("session/cancel", {"sessionId": handle.acp_session_id})
        if not repeated:
            payload = {"acp_session_id": handle.acp_session_id, "permissions_cancelled": asks}
            turn_ledger.publish_code_event(self.app, session_id, "code.turn.cancelled", payload)
            if (turn := handle.turn) is not None:

                async def force_stop() -> None:
                    await asyncio.sleep(_CANCEL_GRACE_S)
                    if handle.turn is turn and handle.user_cancelled and handle.running:
                        logger.warning(
                            "code_stop_forced session_id=%s grace_s=%s", session_id, _CANCEL_GRACE_S
                        )
                        handle.stop_forced = True
                        await worker.close_worker(handle)

                self._spawn(force_stop())
        return True

    async def update_config(
        self,
        session_id: str,
        *,
        engine_id: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        permission_mode: str | None = None,
        auth_mode: AuthMode | None = None,
        engine_options: Mapping[str, Any] | None = None,
    ) -> None:
        """Update live ACP session configuration and persist changes onto ``Session``."""
        session = turn_ledger.require_session(self.app, session_id)
        turn_ledger.persist_config_update(
            self.app,
            session_id,
            session,
            engine_id=engine_id,
            provider_id=provider_id,
            model_id=model_id,
            permission_mode=permission_mode,
            auth_mode=auth_mode,
            engine_options=engine_options,
        )
        handle = self._workers.get(session_id)
        if handle is None or not handle.running:
            return
        if handle.active:
            if engine_options:
                handle.pending_options.update(engine_options)
            return
        cur = (handle.engine_spec.id, handle.auth_mode, handle.provider_id, handle.model_id)
        if any(
            v is not None and v != c
            for v, c in zip((engine_id, auth_mode, provider_id, model_id), cur, strict=True)
        ):
            await self._close_handle(session_id)
        elif engine_options:
            await engine_model.apply_engine_settings(
                self.app, handle, engine_options, include_route=False
            )
            meta = turn_ledger.code_meta(turn_ledger.require_session(self.app, session_id))
            turn_ledger.persist_worker_metadata(self.app, handle, meta)

    async def _close_handle(self, session_id: str) -> None:
        handle = self._workers.pop(session_id, None)
        bridge_mcp.release_bridge(self.app, session_id)
        if handle is not None:
            await worker.close_worker(handle)

    async def close_session(self, session_id: str, *, reason: str = "archived") -> dict[str, Any]:
        """Close the active ACP session via ``session/close`` and stop its worker."""
        handle = self._workers.get(session_id)
        if handle is None or not handle.running:
            return {"method": "session/close", "closed": False, "reason": "worker_not_running"}
        worker.cancel_waits(handle, reason)
        outcome = await worker.close_acp_session(self.app, handle, reason=reason)
        await self._close_handle(session_id)
        return outcome

    async def remove_session(self, session_id: str) -> dict[str, Any]:
        """Close the active ACP session, stop its worker, and delete its isolated home."""
        outcome = await self.close_session(session_id, reason="deleted")
        await asyncio.to_thread(worker.remove_fx_home, self.instance_home, session_id)
        cleanup_lock(self.lock_dir, session_id)
        return outcome

    @contextlib.asynccontextmanager
    async def retiring(self, session_id: str) -> AsyncIterator[None]:
        """Hold a thread while it is deleted: no turn starts, and its idle worker stops first."""
        if self._interactive_open(session_id):
            raise AcpError(
                "Close the interactive terminal before deleting this thread.",
                reason="code_interactive_open",
                session_id=session_id,
            )
        if self.is_active(session_id):
            raise AcpError(_ACTIVE_ON_DELETE, reason="session_active")
        self._retiring.add(session_id)
        try:
            with contextlib.ExitStack() as held:
                try:
                    held.enter_context(run_lock(self.lock_dir, session_id))
                except AcpError as exc:
                    if exc.reason == "run_locked":
                        raise AcpError(_ACTIVE_ON_DELETE, reason="session_active") from exc
                    raise
                await self.close_session(session_id, reason="deleted")
                yield
            await asyncio.to_thread(worker.remove_fx_home, self.instance_home, session_id)
            cleanup_lock(self.lock_dir, session_id)
        finally:
            self._retiring.discard(session_id)

    async def release_idle(self, session_id: str, reason: str = "released") -> bool:
        if (handle := self._workers.get(session_id)) is None or handle.active:
            return False
        await self._close_handle(session_id)
        turn_ledger.publish_code_event(
            self.app,
            session_id,
            "code.worker.released",
            {"reason": reason, "acp_session_id": handle.acp_session_id},
        )
        return True

    def release_idle_sync(self, session_id: str) -> bool:
        """Synchronous hook for ``ResidentLedgerSet`` eviction callbacks."""
        if (handle := self._workers.get(session_id)) is None or handle.active:
            return False
        release = self.release_idle(session_id, "evicted")
        try:
            current: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        target = handle.loop or getattr(getattr(self.app, "state", None), "mcp_app_loop", None)
        if target is not None and target.is_running():
            if current is target:
                current.create_task(release)
                return True
            return bool(
                asyncio.run_coroutine_threadsafe(release, target).result(timeout=_EVICT_TIMEOUT_S)
            )
        if current is not None:
            current.create_task(release)
            return True
        if handle.loop is None:
            return run_in_new_loop(release)
        release.close()
        return False

    async def shutdown(self) -> None:
        self._stopping = True
        for start in list(self._starting.values()):
            start.cancel()
        await asyncio.gather(*self._starting.values(), return_exceptions=True)
        for sid in list(self._workers):
            with contextlib.suppress(AcpError, OSError):
                await self._close_handle(sid)
        await bridge_mcp.close_bridge(self.app)
