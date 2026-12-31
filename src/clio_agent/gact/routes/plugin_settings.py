"""The settings of an installed plugin and the models of its roles: reading and choosing them.

* ``GET /v1/plugins/{marketplace}/{plugin}/settings``: ``{settings: [...], roles: [...]}``, the
  rows of :func:`~clio_agent.plugin_host.settings.setting_rows` and
  :func:`~clio_agent.plugin_host.settings.role_rows`, as the version that runs declares them.
* ``PUT .../settings/{name}`` with ``{"value": ...}``: text, a number, true or false, whichever
  the setting's default is. ``DELETE`` goes back to the default.
* ``PUT /v1/plugins/{marketplace}/{plugin}/roles/{role}`` with ``{"model": {"provider_id": ...,
  "model_id": ...}}``: the model the plugin's requests for that role go to. ``DELETE`` goes back to
  what the plugin suggests, else to the conversation's model.

Each answers the rows. The value is in the person's ``config.yaml``; the plugin reads it the next
time it asks. A running tool server that is started with it starts again on its next use. A secret
is never a setting: it goes to the vault (:mod:`clio_agent.gact.routes.plugin_sign_ins`).
"""

from __future__ import annotations

import logging
import math
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

logger = logging.getLogger(__name__)


def _error(status: int, code: str, message: str) -> HTTPException:
    error = ErrorInfo(error=code, message=message, recoverable=True)
    return HTTPException(status, ErrorEnvelope(error=error).model_dump(exclude_none=True))


def _record(app: FastAPI, marketplace: str, plugin: str) -> Any:
    """The version that runs, else the one that waits."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.authored_trust import find_record  # noqa: PLC0415

    store = plugin_service(app).store
    rows = store.records(store.project_of(marketplace))
    runs = next((r for r in rows if (r.marketplace, r.id) == (marketplace, plugin)), None)
    record = runs or find_record(app, f"{marketplace}/{plugin}")
    if record is None:
        raise _error(404, "plugin_not_installed", f"{marketplace}/{plugin} is not installed")
    return record


def _settings(app: FastAPI, marketplace: str, plugin: str) -> tuple[Any, dict[str, Any]]:
    """What it declares, and the answer that says what its settings and roles are now."""

    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
    from clio_agent.plugin_host.settings import role_rows, setting_rows  # noqa: PLC0415
    from clio_agent.plugins.declaration import RolePart, SettingPart  # noqa: PLC0415

    declared = declaration_of(_record(app, marketplace, plugin))
    return declared, {
        "marketplace": marketplace,
        "plugin": plugin,
        "settings": setting_rows(plugin, declared.of(SettingPart)),
        "roles": role_rows(plugin, declared.of(RolePart)),
    }


def _set_role(
    app: FastAPI, marketplace: str, plugin: str, role: str, model: dict[str, str] | None
) -> dict[str, Any]:
    """Keep the model of a role, and answer the rows."""

    from clio_agent.gact.fleet.entries import account_provider  # noqa: PLC0415
    from clio_agent.plugin_host.settings import set_role_model  # noqa: PLC0415
    from clio_agent.plugins.declaration import RolePart  # noqa: PLC0415

    declared, _rows = _settings(app, marketplace, plugin)
    if all(part.name != role for part in declared.of(RolePart)):
        raise _error(404, "role_not_found", f"{plugin} has no role {role!r}")
    if model is not None and account_provider(model["provider_id"]) is None:
        problem = f"there is no provider {model['provider_id']!r}; connect it in Settings first"
        raise _error(422, "invalid_request", problem)
    set_role_model(plugin, role, model)
    return _settings(app, marketplace, plugin)[1]


def register_plugin_setting_routes(app: FastAPI) -> None:
    """Register the routes."""

    async def change(marketplace: str, plugin: str, name: str, value: Any) -> dict[str, Any]:
        from clio.host import HostError  # noqa: PLC0415
        from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415 - import cycle
            _refresh_agent_tool_gateway,
        )
        from clio_agent.plugin_host.settings import set_setting  # noqa: PLC0415
        from clio_agent.plugins.declaration import SettingPart  # noqa: PLC0415
        from clio_agent.plugins.server_variables import server_variables  # noqa: PLC0415

        def changed() -> tuple[dict[str, Any], bool]:
            declared, _rows = _settings(app, marketplace, plugin)
            part = next((part for part in declared.of(SettingPart) if part.name == name), None)
            if part is None:
                raise _error(404, "setting_not_found", f"{plugin} has no setting {name!r}")
            try:
                set_setting(part, plugin, value)
            except HostError as exc:
                raise _error(422, "invalid_request", str(exc)) from exc
            read = server_variables(_record(app, marketplace, plugin))
            return _settings(app, marketplace, plugin)[1], any(row.name == name for row in read)

        rows, of_server = await run_off_loop(changed)
        if of_server:
            await _refresh_agent_tool_gateway(app)
            logger.info(
                "reason=plugin_setting_changed plugin=%s/%s name=%s", marketplace, plugin, name
            )
        return rows

    @app.get("/v1/plugins/{marketplace}/{plugin}/settings")
    async def list_settings(marketplace: str, plugin: str) -> dict[str, Any]:
        return (await run_off_loop(_settings, app, marketplace, plugin))[1]

    @app.put("/v1/plugins/{marketplace}/{plugin}/settings/{name}")
    async def set_one(marketplace: str, plugin: str, name: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="PUT /v1/plugins/{marketplace}/{plugin}/settings")
        value = body.get("value")
        if not isinstance(value, bool | int | float | str) or (
            isinstance(value, float) and not math.isfinite(value)
        ):
            raise _error(422, "invalid_request", "value must be text, a number, true or false")
        return await change(marketplace, plugin, name, value)

    @app.delete("/v1/plugins/{marketplace}/{plugin}/settings/{name}")
    async def clear_one(marketplace: str, plugin: str, name: str) -> dict[str, Any]:
        return await change(marketplace, plugin, name, None)

    @app.put("/v1/plugins/{marketplace}/{plugin}/roles/{role}")
    async def set_role(
        marketplace: str, plugin: str, role: str, request: Request
    ) -> dict[str, Any]:
        body = await json_body(request, route="PUT /v1/plugins/{marketplace}/{plugin}/roles")
        given = body.get("model")
        given = given if isinstance(given, dict) else {}
        model = {key: str(given.get(key) or "").strip() for key in ("provider_id", "model_id")}
        if not all(model.values()):
            raise _error(422, "invalid_request", "model must have a provider_id and a model_id")
        return await run_off_loop(_set_role, app, marketplace, plugin, role, model)

    @app.delete("/v1/plugins/{marketplace}/{plugin}/roles/{role}")
    async def clear_role(marketplace: str, plugin: str, role: str) -> dict[str, Any]:
        return await run_off_loop(_set_role, app, marketplace, plugin, role, None)


__all__ = ["register_plugin_setting_routes"]
