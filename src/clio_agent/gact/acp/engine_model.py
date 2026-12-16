"""What CLIO tells a coding engine about its model, and what the engine reports back."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.acp import fx_adapter
from clio_agent.gact.acp.types import as_mapping

#: Settings CLIO decides itself: the route, and the permission mode its relay enforces.
CLIO_OWNED_OPTIONS = frozenset({"provider", "model", "mode"})


@dataclass(frozen=True)
class ModelFacts:
    """What CLIO knows of one model's limits and reasoning levels."""

    context_window: int | None = None
    max_output_tokens: int | None = None
    vision: bool | None = None
    efforts: Mapping[str, str] | None = None
    adaptive: bool = False
    source: str = ""
    reason: str = ""


def _pos_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def copilot_facts(row: Mapping[str, Any] | None) -> ModelFacts:
    if not isinstance(caps := as_mapping(row).get("capabilities"), Mapping):
        return ModelFacts(source="copilot_models", reason="copilot_model_not_listed")
    limits, supports = as_mapping(caps.get("limits")), as_mapping(caps.get("supports"))
    out = _pos_int(limits.get("max_output_tokens"))
    win = _pos_int(limits.get("max_context_window_tokens"))
    if win is None and (prompt := _pos_int(limits.get("max_prompt_tokens"))):
        win = prompt + (out or 0)
    lvls, vis = supports.get("reasoning_effort"), supports.get("vision")
    efforts = {str(v): str(v) for v in lvls} if isinstance(lvls, list) else None
    return ModelFacts(
        win,
        out,
        vis if isinstance(vis, bool) else None,
        efforts,
        supports.get("adaptive_thinking") is True,
        "copilot_models",
    )


def model_facts(provider_id: str, model_id: str, api_base: str) -> ModelFacts:
    """Return limits and reasoning efforts for the routed model, with a typed reason on failure."""
    from clio_agent.providers.capabilities.accessor import get_effective_capabilities  # noqa: PLC0415
    from clio_agent.providers.copilot import host_login  # noqa: PLC0415
    from clio_agent.providers.custom_transports import COPILOT_PROVIDER  # noqa: PLC0415

    if provider_id == COPILOT_PROVIDER:
        try:
            return copilot_facts(host_login.model_row(model_id))
        except host_login.HostLoginError as exc:
            return ModelFacts(source="copilot_models", reason=exc.reason)
    caps = get_effective_capabilities(provider_id, api_base, model_id)
    spec, mods = caps.thinking.spec, caps.input_modalities.value
    efforts = (
        {lvl: spec.effort_by_level.get(lvl, lvl) for lvl in spec.levels if lvl != "off"}
        if spec is not None and spec.mechanism == "effort_levels" and spec.levels
        else None
    )
    win, out = _pos_int(caps.context.value), _pos_int(caps.output_max.value)
    vis = ("image" in mods) if mods is not None else None
    facts = ModelFacts(win, out, vis, efforts, efforts is not None, "model_capabilities")
    if facts.context_window is not None or efforts is not None:
        return facts
    return ModelFacts(source="model_capabilities", reason="model_capabilities_unknown")


def effort_fields(protocol: str, value: str, *, adaptive: bool) -> dict[str, Any]:
    if protocol == "anthropic-messages":
        return {
            **({"thinking": {"type": "adaptive"}} if adaptive else {}),
            "output_config": {"effort": value},
        }
    return (
        {"reasoning": {"effort": value}}
        if protocol == "openai-responses"
        else {"reasoning_effort": value}
    )


def facts_frame(facts: ModelFacts) -> dict[str, Any]:
    return {
        "source": facts.source,
        "context_window": facts.context_window,
        "efforts": list(facts.efforts or ()),
        **({"reason": facts.reason} if facts.reason else {}),
    }


def context_frame(update: Mapping[str, Any]) -> dict[str, Any] | None:
    used, size = update.get("used"), update.get("size")
    if not (isinstance(used, int) and isinstance(size, int) and used >= 0 and size >= 0):
        return None
    cost = as_mapping(update.get("cost"))
    c = (
        {"cost": {"amount": cost["amount"], "currency": str(cost.get("currency") or "")}}
        if isinstance(cost.get("amount"), int | float)
        else {}
    )
    return {
        "used": used,
        "size": size,
        "percent": round(used * 100 / size, 1) if size else None,
        **c,
    }


def replayed_image(params: Mapping[str, Any]) -> dict[str, Any] | None:
    """Extract an image block replayed inside a ``user_message_chunk`` during ``session/load``."""
    upd = as_mapping(params.get("update"))
    c = as_mapping(upd.get("content"))
    if upd.get("sessionUpdate") != "user_message_chunk" or c.get("type") != "image":
        return None
    mime, data, uri = (
        str(c.get("mimeType") or "").strip(),
        str(c.get("data") or ""),
        str(c.get("uri") or "").strip(),
    )
    if not mime or not (data or uri):
        return None
    return {
        "message_id": str(upd.get("messageId") or ""),
        "mime_type": mime,
        **({"data": data} if data else {}),
        **({"uri": uri} if uri else {}),
    }


def describes_session(params: Mapping[str, Any]) -> bool:
    return str(as_mapping(params.get("update")).get("sessionUpdate") or "") in (
        "available_commands_update",
        "usage_update",
        "session_info_update",
    )


def state_frames(kind: str, update: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Translate engine session state updates (context, retry, title, commands, plan) into ``code.*`` frames."""
    frames: list[tuple[str, dict[str, Any]]] = []
    if kind == "usage_update" and (ctx := context_frame(update)):
        frames.append(("code.context.update", ctx))
    if kind == "session_info_update":
        if retry := fx_adapter.retry_frame(update):
            frames.append(("code.model.retry", retry))
        if update.get("title"):
            info = {"title": str(update["title"]), "updated_at": str(update.get("updatedAt") or "")}
            frames.append(("code.engine.session_info", info))
    if kind == "available_commands_update":
        seen, cmds = set(), []
        for c in update.get("availableCommands") or ():
            if isinstance(c, Mapping) and (name := str(c.get("name") or "")) and name not in seen:
                seen.add(name)
                hint = str(as_mapping(c.get("input")).get("hint") or "")
                cmds.append(
                    {"name": name, "description": str(c.get("description") or ""), "hint": hint}
                )
        frames.append(("code.engine.commands", {"commands": cmds}))
    if kind == "plan":
        entries = [
            {
                "content": str(e.get("content") or ""),
                "status": str(e.get("status") or "pending"),
                "priority": str(e.get("priority") or ""),
            }
            for e in update.get("entries") or ()
            if isinstance(e, Mapping)
        ]
        frames.append(("code.plan.update", {"entries": entries}))
    return frames


def offered_options(session_result: Any) -> list[dict[str, Any]]:
    raw = as_mapping(session_result).get("configOptions")
    out = []
    for opt in raw if isinstance(raw, list) else ():
        if not isinstance(opt, Mapping) or not opt.get("id"):
            continue
        oid = str(opt["id"])
        vals = [
            {"value": v.get("value"), "name": str(v.get("name") or v.get("value") or "")}
            for v in opt.get("options") or ()
            if isinstance(v, Mapping) and "value" in v
        ]
        out.append(
            {
                "id": oid,
                "name": str(opt.get("name") or oid),
                "category": str(opt.get("category") or ""),
                "type": str(opt.get("type") or "select"),
                "current": opt.get("currentValue"),
                "values": vals,
                "settable": oid not in CLIO_OWNED_OPTIONS,
            }
        )
    return out


def with_kept_options(app: Any, handle: Any, loaded: Any, code_meta: Mapping[str, Any]) -> Any:
    """Keep the thread's last offered settings when ``session/load`` lists none."""
    from clio_agent.gact.acp.turn_ledger import publish_code_event  # noqa: PLC0415

    if isinstance(loaded, Mapping) and isinstance(loaded.get("configOptions"), list):
        return loaded
    raw = code_meta.get("engine_offered")
    kept = [
        {
            "id": o["id"],
            "name": o.get("name") or o["id"],
            "category": o.get("category") or "",
            "type": o.get("type") or "select",
            "currentValue": o.get("current"),
            "options": [
                {"value": v.get("value"), "name": v.get("name")}
                for v in o.get("values") or ()
                if isinstance(v, Mapping)
            ],
        }
        for o in (raw if isinstance(raw, list) else ())
        if isinstance(o, Mapping) and o.get("id")
    ]
    if not kept:
        return loaded
    msg = "the engine's load answer listed no settings; the thread's last set is kept"
    publish_code_event(
        app,
        handle.session_id,
        "code.engine.option",
        reason="load_offered_no_options",
        detail=msg,
        engine_id=handle.engine_spec.id,
    )
    return {**(loaded if isinstance(loaded, Mapping) else {}), "configOptions": kept}


async def _apply_option(
    app: Any, handle: Any, req: tuple[str, dict[str, Any]] | str | None, event: str, unmapped: str
) -> None:
    from clio_agent.gact.acp.turn_ledger import publish_code_event  # noqa: PLC0415
    from clio_agent.gact.acp.types import AcpError  # noqa: PLC0415

    if req is None or handle.client is None:
        return
    if isinstance(req, str):
        reason, detail = req, unmapped
    else:
        method, params = req
        try:
            answer = await handle.client.request(method, params)
        except AcpError as exc:
            rpc = as_mapping(exc.details.get("error"))
            kind = event.rsplit(".", 1)[-1]
            reason = f"{kind}_unmapped" if rpc.get("code") == -32602 else f"{kind}_set_failed"
            detail = str(rpc.get("message") or exc)
        else:
            res = dict(handle.session_result) if isinstance(handle.session_result, Mapping) else {}
            if method == "session/set_config_option":
                opts = answer.get("configOptions") if isinstance(answer, Mapping) else None
                if not isinstance(opts, list):
                    cid, val = params["configId"], params["value"]
                    opts = [
                        {**o, "currentValue": val} if o.get("id") == cid else o
                        for o in res.get("configOptions") or ()
                        if isinstance(o, Mapping)
                    ]
                res["configOptions"] = opts
            elif method == "session/set_model" and isinstance(res.get("models"), Mapping):
                res["models"] = {**res["models"], "currentModelId": params["modelId"]}
            elif isinstance(res.get("modes"), Mapping):
                res["modes"] = {**res["modes"], "currentModeId": params["modeId"]}
            handle.session_result = res
            publish_code_event(app, handle.session_id, event, method=method, **params)
            return
    payload = {"reason": reason, "detail": detail, "engine_id": handle.engine_spec.id}
    publish_code_event(app, handle.session_id, event, payload)
    handle.notes.append({"type": event, "payload": payload})


async def apply_engine_settings(
    app: Any, handle: Any, wanted: Mapping[str, Any] | None, *, include_route: bool = True
) -> None:
    """Apply asking mode, native model, and user-chosen engine options to ``handle``."""
    from clio_agent.gact.acp.engines import mode_request, model_request  # noqa: PLC0415
    from clio_agent.gact.acp.turn_ledger import publish_code_event  # noqa: PLC0415

    if include_route:
        req = mode_request(handle.engine_spec, handle.acp_session_id, handle.session_result)
        await _apply_option(
            app,
            handle,
            req,
            "code.engine.option",
            f"engine advertises no asking mode {handle.engine_spec.ask_mode!r}",
        )
        if handle.auth_mode == "native" and (mid := handle.model_id.strip()) not in ("", "unknown"):
            req = model_request(handle.acp_session_id, handle.session_result, mid)
            await _apply_option(
                app, handle, req, "code.engine.model", f"engine advertises no model {mid!r}"
            )
    offered = {o["id"]: o for o in offered_options(handle.session_result)}
    for oid, val in (wanted or {}).items():
        if (opt := offered.get(oid)) is not None and opt["current"] == val:
            continue
        req = (
            (
                "session/set_config_option",
                {"sessionId": handle.acp_session_id, "configId": oid, "value": val},
            )
            if opt and opt["settable"]
            else "option_unmapped"
        )
        await _apply_option(
            app, handle, req, "code.engine.option", f"engine offers no setting {oid!r}"
        )
    publish_code_event(
        app,
        handle.session_id,
        "code.engine.options",
        {"options": offered_options(handle.session_result)},
    )
