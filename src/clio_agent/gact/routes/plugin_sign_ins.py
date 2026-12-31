"""The sign-ins of an installed plugin, the secrets of its MCP servers, and giving it one.

* ``GET /v1/plugins/{marketplace}/{plugin}/sign-ins``: each with where it goes and its state
  (:class:`~clio_agent.plugins.sign_ins.SignInState`).
* ``PUT .../sign-ins/{name}`` with ``{"secret": "..."}`` keeps a secret in the vault for that
  plugin; ``DELETE`` forgets it. A sign-in that uses a saved connection has nothing to give
  here: the person signs in to the connection itself. A running server that takes the secret
  starts again with it on its next use, and code that waits for it
  (:mod:`clio_agent.plugin_host.key_question`) goes on.

No answer and no error holds a value.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.plugins.declaration import SignInPart
from clio_agent.plugins.sign_ins import secret_names

logger = logging.getLogger(__name__)


def _error(status: int, code: str, message: str) -> HTTPException:
    error = ErrorInfo(error=code, message=message, recoverable=True)
    return HTTPException(status, ErrorEnvelope(error=error).model_dump(exclude_none=True))


def _rows(app: FastAPI, marketplace: str, plugin: str) -> dict[str, Any]:
    from clio_agent.plugins.sign_ins import sign_in_rows  # noqa: PLC0415

    rows = sign_in_rows(marketplace, _declaration(app, marketplace, plugin))
    return {
        "marketplace": marketplace,
        "plugin": plugin,
        "sign_ins": [row.model_dump(mode="json") for row in rows],
    }


def _declaration(app: FastAPI, marketplace: str, plugin: str) -> Any:
    from clio_agent.gact.authored_trust import find_record  # noqa: PLC0415
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415

    record = find_record(app, f"{marketplace}/{plugin}")
    if record is None:
        raise _error(404, "plugin_not_installed", f"{marketplace}/{plugin} is not installed")
    return declaration_of(record)


def _own_secret(app: FastAPI, marketplace: str, plugin: str, name: str) -> None:
    """Raise unless ``name`` is a secret of the plugin's own."""

    declared = _declaration(app, marketplace, plugin)
    part = next((part for part in declared.of(SignInPart) if part.name == name), None)
    if name in secret_names(declared):
        return
    if part is None:
        raise _error(404, "sign_in_not_found", f"{plugin} has no sign-in or secret {name!r}")
    if part.connection is not None:
        raise _error(
            409,
            "sign_in_uses_connection",
            f"{name} uses a connection saved in CLIO: sign in to that connection",
        )


async def _changed(
    app: FastAPI, marketplace: str, plugin: str, rows: dict[str, Any], name: str
) -> dict[str, Any]:
    """Have the servers that take ``name`` start again with what it is now, and no other."""

    from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415 - import cycle
        _refresh_agent_tool_gateway,
    )

    if any(row["name"] == name and row["servers"] for row in rows["sign_ins"]):
        await _refresh_agent_tool_gateway(app)
        logger.info("reason=plugin_secret_changed plugin=%s/%s name=%s", marketplace, plugin, name)
    return rows


def register_plugin_sign_in_routes(app: FastAPI) -> None:
    """Register the routes."""

    @app.get("/v1/plugins/{marketplace}/{plugin}/sign-ins")
    async def list_sign_ins(marketplace: str, plugin: str) -> dict[str, Any]:
        return await run_off_loop(_rows, app, marketplace, plugin)

    @app.put("/v1/plugins/{marketplace}/{plugin}/sign-ins/{name}")
    async def give_secret(
        marketplace: str, plugin: str, name: str, request: Request
    ) -> dict[str, Any]:
        body = await json_body(request, route="PUT /v1/plugins/{marketplace}/{plugin}/sign-ins")
        secret = body.get("secret")

        def keep() -> dict[str, Any]:
            from clio_agent.plugin_host import key_question  # noqa: PLC0415
            from clio_agent.plugins.plugin_secrets import set_plugin_secret  # noqa: PLC0415

            _own_secret(app, marketplace, plugin, name)
            if not isinstance(secret, str):
                raise _error(422, "invalid_request", "secret must be text")
            try:
                set_plugin_secret(marketplace, plugin, name, secret)
            except ValueError as exc:
                raise _error(422, "invalid_request", str(exc)) from exc
            key_question.given(app, marketplace, plugin, name)
            return _rows(app, marketplace, plugin)

        return await _changed(app, marketplace, plugin, await run_off_loop(keep), name)

    @app.delete("/v1/plugins/{marketplace}/{plugin}/sign-ins/{name}")
    async def forget_secret(marketplace: str, plugin: str, name: str) -> dict[str, Any]:
        def forget() -> dict[str, Any]:
            from clio_agent.plugins.plugin_secrets import set_plugin_secret  # noqa: PLC0415

            _own_secret(app, marketplace, plugin, name)
            set_plugin_secret(marketplace, plugin, name, None)
            return _rows(app, marketplace, plugin)

        return await _changed(app, marketplace, plugin, await run_off_loop(forget), name)


__all__ = ["register_plugin_sign_in_routes"]
