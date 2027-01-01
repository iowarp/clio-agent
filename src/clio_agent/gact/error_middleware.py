"""Structured 500s that survive the CORS layer.

Starlette installs ``@app.exception_handler(Exception)`` on
``ServerErrorMiddleware``, which sits *outside* every user middleware —
including ``CORSMiddleware``. An unhandled route error therefore produces a
correctly-structured ``ErrorEnvelope`` that carries **no** CORS headers, and a
browser reports the whole thing as an opaque ``net::ERR_FAILED`` /
"Failed to fetch".

That defeats the no-silent-fallback ground rule at the transport layer: the
server does emit a typed reason, and the web client can never read it. Every
5xx looks identical to the backend being down.

This middleware catches the exception *inside* the CORS layer instead, so the
envelope goes back out as an ordinary response and picks up the CORS headers on
the way. The ``ServerErrorMiddleware`` handler stays as the backstop for
anything raised outside this middleware.

Deliberately a pure ASGI middleware, not ``BaseHTTPMiddleware``: the latter
buffers responses and breaks the SSE streams this server is built around.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "EnvelopeErrorMiddleware",
    "error_code_for_status",
    "install_error_envelope",
    "unhandled_error_envelope",
]

logger = logging.getLogger(__name__)


def error_code_for_status(status_code: int) -> str:
    """Map one HTTP status onto the envelope's ``error`` vocabulary.

    Lives beside the envelope it fills rather than as a closure inside
    ``build_app`` -- it closes over nothing.
    """

    if status_code == 404:
        return "not_found"
    if status_code == 405:
        return "unsupported"
    if status_code in {400, 422}:
        return "validation_error"
    if status_code in {401, 403}:
        return "permission_error"
    if status_code == 423:
        return "vault_locked"
    return "internal_error" if status_code >= 500 else "request_error"


def unhandled_error_envelope(exc: BaseException) -> ErrorEnvelope:
    """Build the structured envelope for an unexpected route failure.

    Shared with ``app.py``'s ``ServerErrorMiddleware`` handler so both paths
    produce a byte-identical body; a client must not be able to tell which
    layer caught the error.
    """

    return ErrorEnvelope(
        error=ErrorInfo(
            error="internal_error",
            message="Unhandled server error.",
            details={
                "original_error": type(exc).__name__,
                "original_message": str(exc),
            },
            recoverable=False,
        )
    )


# Readable before the task runtime is up: readiness, identity, shutdown, the sandbox
# verdict, and the composer's provider/workspace lists so the UI shell opens at once.
_AVAILABLE_WHILE_STARTING = frozenset(
    {
        "/v1/health",
        "/v1/capabilities",
        "/v1/server/shutdown",
        "/v1/desktop/shutdown",
        "/v1/system/sandbox",
        "/v1/providers",
        "/v1/workspaces",
    }
)


def _available_while_starting(app: object, method: str, path: str) -> bool:
    if path in _AVAILABLE_WHILE_STARTING or path.startswith("/v1/sign-in"):
        return True
    if method == "GET" and (
        path == "/v1/plugin-pages"
        or (path.startswith("/v1/plugin-pages/") and path.endswith("/status"))
    ):
        return True
    if method == "GET" and path == "/v1/sessions":
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        index = getattr(sessions, "index", None)
        return bool(index is not None and getattr(index, "readable", False))
    return False


STARTUP_RETRY_AFTER_S = 1
# ``/v1/health`` answers (``overall_status: ready``) before the task runtime is up, so a
# client or person submitting a first turn right after the window opens waits cleanly on
# the start instead of hitting a 503.
_WAITS_FOR_START = frozenset({("PUT", "/v1/providers/lm"), ("POST", "/v1/sessions")})
STARTUP_WRITE_WAIT_S = 30.0


def _waits_for_startup(method: str, path: str) -> bool:
    if (method, path) in _WAITS_FOR_START:
        return True
    if method == "POST" and path.startswith("/v1/plugin-pages/") and path.endswith("/open"):
        return True
    return method == "POST" and path.startswith("/v1/sessions/") and path.endswith("/messages")


async def _settled_start(starting: asyncio.Future[None], method: str, path: str) -> bool:
    """Wait, bounded, for the task runtime start before one write; ``True`` once done."""
    if not starting.done() and _waits_for_startup(method, path):
        await asyncio.wait({starting}, timeout=STARTUP_WRITE_WAIT_S)
    return starting.done()


def _startup_refusal(app: object, failed: bool) -> JSONResponse:
    """The 503 for an API call that needs the task runtime before it is ready.

    While starting it says so unambiguously: ``details.readiness`` matches
    ``/v1/health``'s ``readiness``, ``details.starting`` lists what is still coming up,
    and ``Retry-After`` tells a client when to ask again. Once the start failed it says
    why, in the failure's own plain words (``details.reason`` is its typed reason).
    """
    from clio_agent.gact import boot_timing  # noqa: PLC0415 - keep the middleware import light

    if failed:
        failure = boot_timing.startup_failure(app) or {
            "reason": boot_timing.STARTUP_FAILED,
            "message": "Durable task services are unavailable.",
        }
        info = ErrorInfo(
            error="task_runtime_unavailable",
            message=failure["message"],
            details={"readiness": "failed", "reason": failure["reason"]},
            recoverable=True,
        )
        return JSONResponse(
            status_code=503, content=ErrorEnvelope(error=info).model_dump(exclude_none=True)
        )

    _, pending = boot_timing.readiness(app)
    info = ErrorInfo(
        error="task_runtime_starting",
        message="Durable task services are starting.",
        details={"readiness": "starting", "starting": pending or ["task_runtime"]},
        recoverable=True,
        retry_after_s=STARTUP_RETRY_AFTER_S,
    )
    return JSONResponse(
        status_code=503,
        content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
        headers={"Retry-After": str(STARTUP_RETRY_AFTER_S)},
    )


# Allowed once an owner-requested shutdown has been accepted so duplicate
# shutdown calls remain idempotent while all other API work stops immediately.
_ALLOWED_DURING_SHUTDOWN = frozenset({"/v1/server/shutdown", "/v1/desktop/shutdown"})


def _shutdown_refusal() -> JSONResponse:
    """Fast-fail new API work once managed shutdown has been accepted."""
    info = ErrorInfo(
        error="server_shutting_down",
        message="Server is shutting down.",
        details={"readiness": "stopping"},
        recoverable=True,
    )
    return JSONResponse(
        status_code=503,
        content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
        headers={"Connection": "close"},
    )


class EnvelopeErrorMiddleware:
    """Return the GACT error envelope from inside the CORS layer.

    Install it *before* ``CORSMiddleware`` so that CORS ends up outermost:
    Starlette treats the most recently added middleware as the outer one.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        app = scope.get("app")
        starting = getattr(getattr(app, "state", None), "task_runtime_start", None)
        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "")
        if (
            path.startswith("/v1/")
            and getattr(getattr(app, "state", None), "managed_shutdown_owner", None) is not None
            and path not in _ALLOWED_DURING_SHUTDOWN
        ):
            await _shutdown_refusal()(scope, receive, send)
            return
        # Only the API waits for the task runtime: the web UI's shell and assets load at
        # once, so it can show the startup state instead of a raw JSON 503.
        if (
            starting is not None
            and path.startswith("/v1/")
            and not _available_while_starting(app, method, path)
        ):
            done = await _settled_start(starting, method, path)
            if getattr(getattr(app, "state", None), "managed_shutdown_owner", None) is not None:
                await _shutdown_refusal()(scope, receive, send)
                return
            failed = done and (starting.cancelled() or starting.exception() is not None)
            if failed or not done:
                await _startup_refusal(app, failed)(scope, receive, send)
                return

        response_started = False

        async def _send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception as exc:
            if response_started:
                # Headers are already on the wire — typically a streaming SSE
                # response that failed mid-flight. Replacing it is impossible;
                # re-raise so ServerErrorMiddleware records it rather than
                # swallowing the failure here.
                raise
            # The envelope carries the type and message, never the traceback —
            # so without this the only record of WHERE a 500 came from is gone.
            # Catching the exception here also stops ServerErrorMiddleware from
            # ever seeing (and logging) it.
            logger.exception(
                "unhandled error serving %s %s",
                scope.get("method", "?"),
                scope.get("path", "?"),
            )
            from clio_agent.gact import core_write_refusal  # noqa: PLC0415

            refused = core_write_refusal.unhandled_refusal(exc, scope)
            response = refused or JSONResponse(
                status_code=500,
                content=unhandled_error_envelope(exc).model_dump(exclude_none=True),
            )
            await response(scope, receive, send)


def install_error_envelope(app: FastAPI) -> None:
    """Wire both unhandled-error paths onto ``app``.

    Call BEFORE adding ``CORSMiddleware`` so that CORS ends up outermost and
    can stamp the envelope this middleware produces.

    Registers two layers that must agree:

    * ``EnvelopeErrorMiddleware`` — catches route errors inside the CORS layer,
      which is the only place a 5xx body can reach a browser.
    * the ``Exception`` handler on ``ServerErrorMiddleware`` — the backstop for
      anything raised further out, sharing the same envelope builder so the two
      are indistinguishable to a client.

    Both live here rather than in ``app.py`` so the pairing has one owner; they
    are only correct together.
    """

    app.add_middleware(EnvelopeErrorMiddleware)
    app.state._error_envelope_installed = True

    @app.exception_handler(Exception)
    async def _unhandled(_request: object, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=unhandled_error_envelope(exc).model_dump(exclude_none=True),
        )


def install_typed_error_handlers(app: FastAPI) -> None:
    """Register HTTP and request-validation errors in the GACT envelope."""
    from clio_schemas.vault import (
        ConsentRequired,
        CredentialExpired,
        CredentialMissing,
        SignInRequired,
        SwarmOff,
        VaultError,
    )

    from clio_agent.gact.model_policy import install_refusal_handler
    from clio_agent.gact.task_history import RecordingUnconfirmed
    from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError

    install_refusal_handler(app)

    @app.exception_handler(SecretVaultLockedError)
    async def _vault_locked(_request: object, _exc: SecretVaultLockedError) -> JSONResponse:
        return JSONResponse(
            status_code=423,
            content=ErrorEnvelope(
                error=ErrorInfo(
                    error="vault_locked",
                    message=(
                        "The encrypted credential vault is locked. "
                        "Unlock it in Security settings or run `clio auth unlock`."
                    ),
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )

    @app.exception_handler(SecretStoreBlockedError)
    async def _secret_store_blocked(_request: object, exc: SecretStoreBlockedError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content=ErrorEnvelope(
                error=ErrorInfo(
                    error="secret_store_policy_blocked",
                    message=str(exc) or "Sign-in storage is blocked by organization policy.",
                    recoverable=False,
                )
            ).model_dump(exclude_none=True),
        )

    @app.exception_handler(VaultError)
    async def _vault_error(_request: object, exc: VaultError) -> JSONResponse:
        if isinstance(exc, CredentialMissing):
            status_code = 404
        elif isinstance(exc, (CredentialExpired, SignInRequired)):
            status_code = 401
        elif isinstance(exc, (SwarmOff, ConsentRequired)):
            status_code = 403
        else:
            status_code = 400
        return JSONResponse(
            status_code=status_code,
            content=ErrorEnvelope(
                error=ErrorInfo(
                    error=str(exc.code),
                    message=exc.message,
                    details=exc.to_payload().model_dump(mode="json"),
                    recoverable=not isinstance(exc, SwarmOff),
                )
            ).model_dump(exclude_none=True),
        )

    @app.exception_handler(RecordingUnconfirmed)
    async def _recording_unconfirmed(_request: object, exc: RecordingUnconfirmed) -> JSONResponse:
        """Classify the existing durable-admission hold as a retryable service refusal."""
        from clio_agent.gact import core_write_refusal  # noqa: PLC0415

        if (refused := core_write_refusal.recording_refusal(_request)) is not None:
            return refused  # clio-core is refusing writes: say so, typed (MC-F3)
        return JSONResponse(
            status_code=503,
            content=ErrorEnvelope(
                error=ErrorInfo(
                    error="core_recording_unconfirmed",
                    message="Conversation history is recovering. Try again when the service is ready.",
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )

    @app.exception_handler(HTTPException)
    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: object, exc: StarletteHTTPException) -> JSONResponse:
        """Wrap HTTPExceptions in the v0.2 error envelope."""

        if isinstance(exc.detail, dict) and "error" in exc.detail:
            # Already an envelope (caller built one explicitly).
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.detail,
                headers=exc.headers,
            )
        envelope = ErrorEnvelope(
            error=ErrorInfo(
                error=error_code_for_status(exc.status_code),
                message=str(exc.detail) if exc.detail else "",
                recoverable=exc.status_code < 500,
            )
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=envelope.model_dump(exclude_none=True),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: object, exc: RequestValidationError
    ) -> JSONResponse:
        """Wrap FastAPI request validation failures in the GACT envelope."""

        envelope = ErrorEnvelope(
            error=ErrorInfo(
                error="validation_error",
                message="Request validation failed.",
                # Validation can fail on another field while its input still contains
                # the entire credential-bearing body. Never echo raw inputs/context.
                details={
                    "errors": jsonable_encoder(
                        [
                            {key: row[key] for key in ("type", "loc", "msg") if key in row}
                            for row in exc.errors()
                        ]
                    )
                },
                recoverable=True,
            )
        )
        return JSONResponse(
            status_code=422,
            content=envelope.model_dump(exclude_none=True),
        )
