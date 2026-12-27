"""The model-provider policy on the server's surfaces.

:mod:`clio_agent.policy.model_providers` decides whether a provider may be used. This
module says the answer where a person or a script reads it: the HTTP refusal, a failed
turn's error, the state of the server's own model, and the trace when CLIO goes on with
another model than a configured one.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from clio_agent import conf
from clio_agent.policy.model_providers import (
    ProviderNotAllowed,
    provider_refusal,
    require_provider,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import ErrorInfo

logger = logging.getLogger(__name__)

#: The semantic event for a configured model that was passed over.
PROVIDER_REFUSED_EVENT = "model.provider.refused"


def refusal_info(refusal: ProviderNotAllowed, **details: Any) -> ErrorInfo:
    """The one error every surface shows for ``refusal``."""

    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    return ErrorInfo(
        error=refusal.code,
        message=str(refusal),
        details={**details, **refusal.details()},
        recoverable=True,
    )


def refusal_in(exc: BaseException) -> ProviderNotAllowed | None:
    """The refusal ``exc`` is, wraps or was caused by."""

    from clio_agent.providers.terminal_signal import exception_tree  # noqa: PLC0415

    return next((n for n in exception_tree(exc) if isinstance(n, ProviderNotAllowed)), None)


def install_refusal_handler(app: FastAPI) -> None:
    """Answer 403 with the typed refusal wherever a route meets a provider off the list."""

    from fastapi.responses import JSONResponse  # noqa: PLC0415

    from clio_agent.gact.types import ErrorEnvelope  # noqa: PLC0415

    @app.exception_handler(ProviderNotAllowed)
    async def _not_allowed(_request: object, exc: ProviderNotAllowed) -> JSONResponse:
        envelope = ErrorEnvelope(error=refusal_info(exc))
        return JSONResponse(status_code=403, content=envelope.model_dump(exclude_none=True))


def configured_model(app: FastAPI) -> dict[str, str]:
    """``{provider_id, model_id}`` this server was told to run on; empty when nothing was.

    A model chosen while it runs, else the one its configuration names, else the one its
    agent was built with. A server whose configured model is refused has no agent for it, or
    one that a conversation's own model built, so the agent alone would hide the refusal.
    """

    from clio_agent.gact.providers.boot_selection import explicit_lm_provider  # noqa: PLC0415
    from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

    if not getattr(app.state, "lm_config", None) and explicit_lm_provider():
        # Read here, not from the resolved configuration: that also asks for a credential.
        model = conf.resolve("lm.model", env="CLIO_LM_MODEL", default="", cast=conf.as_str)
        return {"provider_id": explicit_lm_provider(), "model_id": model}
    active = _active_lm_model_ref(app)
    return {"provider_id": active["provider_id"], "model_id": active["model_id"]}


def server_model_refusal(app: FastAPI) -> ProviderNotAllowed | None:
    """Why the server's own model may not run, or ``None``."""

    return provider_refusal(configured_model(app)["provider_id"])


def require_message_model(app: FastAPI, *candidates: Any) -> None:
    """Refuse a message whose model is off the list, before anything else is looked at.

    ``candidates`` are the model references a message is resolved from, in order; with none
    of them the server's own model runs.

    Raises:
        ProviderNotAllowed: The policy does not allow its provider.
    """

    from clio_agent.gact.providers.config import _model_ref_dict  # noqa: PLC0415
    from clio_agent.gact.providers.config import _model_ref_is_empty as empty  # noqa: PLC0415

    named = next((ref for ref in candidates if ref is not None and not empty(ref)), None)
    ref = _model_ref_dict(named) if named is not None else configured_model(app)
    require_provider(ref["provider_id"], at="message")


def require_model_ref(value: Any, *, at: str) -> None:
    """Refuse a chosen model (a reference, a dict or ``None``) of a provider off the list.

    Raises:
        ProviderNotAllowed: The policy does not allow its provider.
    """

    if value is None:
        return
    provider = value.get("provider_id") if isinstance(value, dict) else value.provider_id
    require_provider(str(provider or ""), at=at)


def usable_choice(
    choice: dict[str, str] | None, *, role: str, session_id: str = ""
) -> dict[str, str] | None:
    """The model configured for ``role`` (``{provider_id, model_id}``), or ``None``.

    One whose provider the policy does not allow counts as not set, so the role goes on to
    the next model it would use; the log and the session's trace say so.
    """

    refusal = provider_refusal(choice["provider_id"]) if choice else None
    if refusal is None:
        return choice
    _record_passed_over(refusal, role=role, session_id=session_id)
    return None


def _record_passed_over(refusal: ProviderNotAllowed, *, role: str, session_id: str) -> None:

    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    sid = session_id or context.active_session_id()
    logger.warning(
        "the model configured for %s is not used reason=%s provider=%s session=%s",
        role,
        refusal.code,
        refusal.provider_id,
        sid,
    )
    app = context.active_app()
    if app is None or not sid:
        return
    _emit_semantic_event(
        app,
        sid,
        PROVIDER_REFUSED_EVENT,
        turn_id=context.active_turn_id(),
        status="blocked",
        summary=f"The model configured for {role} was not used: {refusal}",
        payload={"role": role, **refusal.details()},
    )


__all__ = [
    "PROVIDER_REFUSED_EVENT",
    "configured_model",
    "install_refusal_handler",
    "refusal_in",
    "refusal_info",
    "require_message_model",
    "require_model_ref",
    "server_model_refusal",
    "usable_choice",
]
