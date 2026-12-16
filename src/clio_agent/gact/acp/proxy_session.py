"""One Code session's model proxy: its route, its turn-start checks and its spend gate."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

from clio_agent.gact.acp import proxy_wire, turn_ledger
from clio_agent.gact.acp.model_proxy import AcpModelProxy, ProxyRefusal, UsageCallback
from clio_agent.gact.acp.types import AcpError, AcpUsage
from clio_agent.gact.fleet.spend import Spend
from clio_agent.gact.run_limits import RunLimitReached, check_before_step
from clio_agent.providers.codex.errors import CodexAuthError
from clio_agent.providers.http_wire import WireRoute, WireRouteError, wire_route

_FAILURE_TITLES = {
    "upstream_overloaded": "{provider} is overloaded",
    "upstream_rate_limited": "{provider} is rate limiting this account",
    "upstream_plan_limit": "{provider} reports the account's plan limit is reached",
    "upstream_unauthorized": "{provider} refused the account's sign-in",
    "upstream_forbidden": "{provider} refused this request",
    "upstream_rejected": "{provider} rejected the request",
    "upstream_server_error": "{provider} failed the request",
    "upstream_unreachable": "{provider} could not be reached",
    "upstream_stream_interrupted": "{provider}'s response broke off",
}


def session_route(app: Any, provider_id: str, model_id: str) -> WireRoute:
    """``provider_id``'s upstream as this server resolves it, refreshed now."""
    from clio_agent.providers.lm_spec import same_provider_identity  # noqa: PLC0415

    spec = getattr(getattr(getattr(app, "state", None), "provider_profiles", None), "default", None)
    if spec is not None and provider_id and same_provider_identity(provider_id, spec):
        return wire_route(
            provider_id,
            model_id=model_id,
            api_base=str(getattr(spec, "api_base", "") or ""),
            provider_options=dict(getattr(spec, "provider_options", None) or {}),
            credential_ref=str(getattr(spec, "credential_ref", "") or ""),
        )
    return wire_route(provider_id, model_id=model_id)


def _recorded_spend(app: Any, sid: str, model_ref: str) -> tuple[float, int]:
    row = (getattr(app.state.sessions.get(sid), "usage_by_model", None) or {}).get(model_ref)
    spend = Spend.from_row(row if isinstance(row, Mapping) else {})
    return spend.cost_usd, spend.tokens


def _gate(
    app: Any, sid: str, model_ref: str, at_start: tuple[float, int], usage: AcpUsage
) -> ProxyRefusal | None:
    cost_now, tokens_now = _recorded_spend(app, sid, model_ref)
    try:
        check_before_step(
            app,
            sid,
            in_flight_usd=max(0.0, float(usage.cost_usd or 0.0) - (cost_now - at_start[0])),
            in_flight_tokens=max(0, usage.total_tokens - (tokens_now - at_start[1])),
        )
    except RunLimitReached as exc:
        return ProxyRefusal(429, exc.error_type, str(exc), code=proxy_wire.QUOTA_CODE)
    return None


def failure_notice(failure: Mapping[str, Any]) -> dict[str, str]:
    """The thread's warning line for a model failure that ended the turn."""
    provider, reason = (
        str(failure.get("provider_id") or "The model provider"),
        str(failure.get("reason") or ""),
    )
    msg = str(failure.get("upstream_message") or failure.get("message") or "").rstrip(" .:")
    if reason == "upstream_retry_budget_exhausted":
        cause = _FAILURE_TITLES.get(str(failure.get("upstream_reason") or ""))
        head = cause.format(provider=provider) if cause else f"{provider} kept failing"
    elif tpl := _FAILURE_TITLES.get(reason):
        head = tpl.format(provider=provider)
    elif reason.startswith("upstream_"):
        head = f"{provider} ended the response"
    else:
        head, msg = (msg[:1].upper() + msg[1:]) or reason, ""
    code = str(failure.get("upstream_code") or "")
    detail = f"{code}: {msg}" if code and msg and msg != code else code or msg
    title = f"{head} ({detail})" if detail else head
    if reason == "upstream_retry_budget_exhausted":
        title += f"; the turn stopped after {failure.get('resends')} resends"
    if isinstance(retry := failure.get("retry_after_s"), int | float) and not isinstance(
        retry, bool
    ):
        title += f". Retry in {round(retry)} s"
    return {"severity": "warning", "title": title, "reason": reason}


def open_session_proxy_failure(app: Any, sid: str, failure: dict[str, Any]) -> None:
    turn_ledger.note_code_event(app, sid, "code.model.failed", failure)
    if not failure.get("transient"):
        turn_ledger.note_code_event(app, sid, "code.notice", failure_notice(failure))


async def _guard_delegation(app: Any, session: Any, provider_id: str, model_id: str) -> None:
    if not (parent := str(getattr(session, "parent_session_id", "") or "")):
        return
    from clio_agent.gact.fleet.guard import guard_spending  # noqa: PLC0415

    if (
        ref := await guard_spending(
            app,
            parent,
            {"source": "explicit", "ran": {"provider_id": provider_id, "model_id": model_id}},
        )
    ) is not None:
        raise AcpError(
            str(ref.get("error") or "delegated spending refused"),
            reason=str(ref.get("reason") or "model_spending_not_allowed"),
            provider_id=provider_id,
            model_id=model_id,
        )


async def open_session_proxy(
    app: Any,
    session: Any,
    provider_id: str,
    model_id: str,
    *,
    on_usage: UsageCallback | None = None,
) -> tuple[AcpModelProxy, WireRoute]:
    """A started proxy for ``session``'s engine on ``provider_id/model_id`` and its route."""
    try:
        route = session_route(app, provider_id, model_id)
    except (WireRouteError, CodexAuthError) as exc:
        raise AcpError(
            str(exc),
            reason=exc.reason if isinstance(exc, WireRouteError) else "codex_auth_failed",
            provider_id=provider_id,
        ) from exc
    await _guard_delegation(app, session, provider_id, model_id)
    sid, mref = str(getattr(session, "id", "") or ""), f"{provider_id}/{model_id}"
    proxy = AcpModelProxy(
        provider_id=provider_id,
        model_id=model_id,
        upstream_resolver=lambda pid: session_route(app, pid, model_id),
        on_usage=on_usage,
        gate=partial(_gate, app, sid, mref, _recorded_spend(app, sid, mref)),
        on_failure=partial(open_session_proxy_failure, app, sid),
    )
    await proxy.start()
    return proxy, route
