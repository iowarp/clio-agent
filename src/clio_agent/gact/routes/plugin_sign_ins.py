"""The sign-ins of an installed plugin, and giving it a secret of its own.

* ``GET /v1/plugins/{marketplace}/{plugin}/sign-ins``: each with its hosts and its state
  (:class:`~clio_agent.plugins.sign_ins.SignInState`).
* ``PUT .../sign-ins/{name}`` with ``{"secret": "..."}`` keeps a secret in the vault for that
  plugin; ``DELETE`` forgets it. A sign-in that uses a saved connection has nothing to give
  here: the person signs in to the connection itself.

No answer and no error holds a value.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.plugins.declaration import SignInPart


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
    if part is None:
        raise _error(404, "sign_in_not_found", f"{plugin} lists no sign-in {name!r}")
    if part.connection is not None:
        raise _error(
            409,
            "sign_in_uses_connection",
            f"{name} uses a connection saved in CLIO: sign in to that connection",
        )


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
            from clio_agent.plugins.plugin_secrets import set_plugin_secret  # noqa: PLC0415

            _own_secret(app, marketplace, plugin, name)
            if not isinstance(secret, str):
                raise _error(422, "invalid_request", "secret must be text")
            try:
                set_plugin_secret(marketplace, plugin, name, secret)
            except ValueError as exc:
                raise _error(422, "invalid_request", str(exc)) from exc
            return _rows(app, marketplace, plugin)

        return await run_off_loop(keep)

    @app.delete("/v1/plugins/{marketplace}/{plugin}/sign-ins/{name}")
    async def forget_secret(marketplace: str, plugin: str, name: str) -> dict[str, Any]:
        def forget() -> dict[str, Any]:
            from clio_agent.plugins.plugin_secrets import set_plugin_secret  # noqa: PLC0415

            _own_secret(app, marketplace, plugin, name)
            set_plugin_secret(marketplace, plugin, name, None)
            return _rows(app, marketplace, plugin)

        return await run_off_loop(forget)


__all__ = ["register_plugin_sign_in_routes"]
