"""Plugin, agent and session-agent routes.

* ``/v1/plugins`` -- installed plugins and packs (the + menu's catalog),
  marketplaces, install, the trust step, update, uninstall and ``plugin check``.
* ``/v1/plugins/questions/{id}`` -- an open question about trusting a plugin
  (:mod:`~clio_agent.gact.trust_question`), and having CLIO review its code.
* ``/v1/agents`` -- installed agents and user agents (parent plus delta),
  resolution previews (provenance and the composed prompt) and the cascade
  preview for removing a plugin.
* ``/v1/sessions/{sid}/agent`` -- the session's pinned resolution; a PATCH adds
  or removes plugins inside the live session and pins the new resolution.

Every failure is a typed error envelope carrying the resolver's diagnostics.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact import (
    connector_plugins,
    plugin_authoring,
    plugin_questions,
    plugin_review,
    session_warmup,
)
from clio_agent.gact.agents import prompt_basis
from clio_agent.gact.agents.resolution import (
    AGENT_DELTA_KEY,
    AGENT_RESOLUTION_KEY,
    SUBAGENT_KEY,
    SessionAgentUnavailable,
    pin_session_agent,
    plugin_service,
    session_delta,
    session_is_delegated,
    session_model_id,
    session_provider_id,
    session_resolution,
    session_withheld_tools,
)
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.lm import sent_prompt
from clio_agent.plugins import personal_state
from clio_agent.plugins.check import check
from clio_agent.plugins.compose_final import final_prompt_text
from clio_agent.plugins.inspection import inspect_plugin_files
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.resolve import Delta, Resolution, ResolutionError
from clio_agent.plugins.service import AgentNotFound
from clio_agent.plugins.store import StoreError

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _error(status: int, code: str, message: str, **details: Any) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, details=details, recoverable=True)
        ).model_dump(exclude_none=True),
    )


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, StoreError):
        if exc.code in {"user_agent_exists", "user_agent_cycle", "marketplace_protected"}:
            return _error(409, exc.code, str(exc), **exc.details)
        status = (
            404 if exc.code.endswith("not_installed") or exc.code.endswith("not_found") else 422
        )
        return _error(status, exc.code, str(exc), **exc.details)
    if isinstance(exc, AgentNotFound):
        return _error(404, exc.reason, str(exc), ref=exc.ref)
    if isinstance(exc, ResolutionError):
        return _error(
            422,
            "agent_resolution_failed",
            str(exc),
            errors=[row.to_dict() for row in exc.diagnostics],
        )
    if isinstance(exc, SessionAgentUnavailable):
        return _error(422, exc.reason, str(exc), ref=exc.ref, errors=exc.errors)
    if isinstance(exc, ValueError):
        return _error(422, "invalid_request", str(exc))
    raise exc


async def _compact_for_change(app: FastAPI, sid: str) -> dict[str, Any]:
    """Compact now so a plugin change joins the prompt (``apply: "compact"``).

    Compaction settles the prompt basis itself, including a manual one with
    nothing to fold (a typed skip). One that fails leaves the change held as a
    note until the next compaction, and its typed error is returned.
    """

    from clio_agent.gact.compaction import CompactionError, compact_session_context  # noqa: PLC0415

    try:
        return await _call(compact_session_context, app, sid, trigger="manual")
    except CompactionError as exc:
        return {"compacted": False, "error": exc.envelope()}


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run a store or resolver call off the loop and map its typed errors."""

    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except (StoreError, AgentNotFound, ResolutionError, SessionAgentUnavailable, ValueError) as exc:
        raise _translate(exc) from exc


_UNSET: Any = object()


def plugin_row(
    record: PluginRecord,
    *,
    trusted: bool,
    pending: bool = False,
    unavailable: Any = _UNSET,
) -> dict[str, Any]:
    """A plugin or pack as the + menu lists it."""
    if unavailable is _UNSET:
        from clio_agent.gact.external_agents.availability import (  # noqa: PLC0415
            plugin_unavailable_dict,
        )

        unavailable = plugin_unavailable_dict(record, trusted=trusted)
    return {
        "id": record.id,
        "title": str(record.host.get("title") or ""),
        "ref": f"{record.marketplace}/{record.id}",
        "version": record.version,
        "description": record.description,
        "kind": record.kind,
        "format": record.format,
        "marketplace": record.marketplace,
        "requires": list(record.requires),
        "members": list(record.members),
        "tools": record.tool_names(),
        "skills": [row.id for row in record.skills],
        "mcp_servers": sorted(record.mcp_servers),
        "subagents": [row.id for row in record.subagents],
        "flows": [row.id for row in record.flows],
        "hooks": [row.id for row in record.hooks],
        "commands": [row.id for row in record.commands],
        "catalogs": [row.id for row in record.catalogs],
        "fragments": [row.id for row in record.fragments],
        "platforms": list(record.platforms),
        "external_agent": dict(record.external_agent) if record.external_agent else None,
        "unavailable": unavailable,
        "trusted": trusted,
        "pending_trust": pending,
        # Of one of the person's plugin files that runs: the version in the file, when that is
        # another (``personal_state.waits``).
        "waiting": None,
        "diagnostics": [row.to_dict() for row in record.diagnostics],
        # Follows a connector (CN9 *Amended*): a conversation adds it while that
        # connector is on; the listing adds ``connector`` (``gact.connector_plugins``).
        "follows": record.follows,
    }


def resolution_view(resolution: Resolution) -> dict[str, Any]:
    """A resolution with the composed prompt's sections attributed to their plugins.

    A connector's plugin (CN9 *Amended*) keeps its own provenance (the person added it)
    and names its connector, ``{id, name, logo_url, logo_dark_url}``.
    """

    view = {**resolution.to_dict(), "tool_names": resolution.tool_names}
    if any(row.get("follows") for row in view["plugins"]):
        from clio_agent.connectors.state import all_entries  # noqa: PLC0415

        entries = all_entries()

        def brief(connector_id: str) -> dict[str, Any]:
            found = entries.get(connector_id)
            return {
                "id": connector_id,
                "name": found.name if found is not None else "",
                **(found.logo_urls() if found is not None else {"logo_url": None}),
            }

        view["plugins"] = [
            {**row, "connector": brief(row["follows"])} if row.get("follows") else row
            for row in view["plugins"]
        ]
    return view


def _delta_from(body: Mapping[str, Any]) -> Delta:
    def values(key: str) -> tuple[str, ...]:
        raw = body.get(key) or []
        if not isinstance(raw, list):
            raise ValueError(f"{key} must be a list of plugin references")
        return tuple(str(value) for value in raw)

    return Delta(values("add"), values("remove"))


def _query_delta(request: Request) -> Delta:
    params = request.query_params
    return Delta(tuple(params.getlist("add")), tuple(params.getlist("remove")))


def register_plugin_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the plugin, agent and session-agent routes."""
    from clio_agent.gact.routes.extensions import register_extension_routes  # noqa: PLC0415
    from clio_agent.gact.routes.plugin_settings import (  # noqa: PLC0415
        register_plugin_setting_routes,
    )
    from clio_agent.gact.routes.plugin_sign_ins import (  # noqa: PLC0415
        register_plugin_sign_in_routes,
    )

    register_extension_routes(app)
    register_plugin_setting_routes(app)
    register_plugin_sign_in_routes(app)

    async def installed_changed() -> None:
        plugin_authoring.installed_changed(app)
        if manager := getattr(app.state, "external_agents", None):
            await manager.retire_changed_plugins()

    # ----------------------------------------------------------- plugins
    @app.get("/v1/plugins")
    async def list_plugins() -> dict[str, Any]:
        from clio_agent.gact.external_agents.availability import (  # noqa: PLC0415
            check_acp_availability_async,
            evaluate_static_availability,
        )
        from clio_agent.gact.external_agents.types import (  # noqa: PLC0415
            ExternalAgentDeclaration,
        )

        service = plugin_service(app)

        def snapshot() -> tuple[
            list[tuple[PluginRecord, bool]],
            list[PluginRecord],
            dict[int, dict[str, Any] | None],
            list[tuple[PluginRecord, ExternalAgentDeclaration]],
            dict[str, Any] | None,
        ]:
            service.ready()
            store = service.store
            plugin_questions.notice(app, None)  # a plugin file saved or changed since
            records = list(store.records())
            trusted_records = [(record, store.trusted(record)) for record in records]
            pending = list(store.pending())
            unavailable_by_id: dict[int, dict[str, Any] | None] = {}
            acp_probed: list[tuple[PluginRecord, ExternalAgentDeclaration]] = []
            for record, is_trusted in trusted_records:
                decided, decl = evaluate_static_availability(record, trusted=is_trusted)
                if decided is not None:
                    unavailable_by_id[id(record)] = decided.to_unavailable_dict()
                elif decl is not None:
                    acp_probed.append((record, decl))
            for record in pending:
                decided, decl = evaluate_static_availability(record, trusted=False)
                if decided is not None:
                    unavailable_by_id[id(record)] = decided.to_unavailable_dict()
                elif decl is not None:
                    acp_probed.append((record, decl))
            return trusted_records, pending, unavailable_by_id, acp_probed, service.ready_error

        trusted_records, pending, unavailable_by_id, acp_probed, ready_error = await _call(snapshot)
        for record, decl in acp_probed:
            unavailable_by_id[id(record)] = (
                await check_acp_availability_async(record, decl)
            ).to_unavailable_dict()

        def build_rows() -> dict[str, Any]:
            trusted_map = {id(record): is_trusted for record, is_trusted in trusted_records}

            def row_fn(
                record: PluginRecord, *, trusted: bool, pending: bool = False
            ) -> dict[str, Any]:
                return plugin_row(
                    record,
                    trusted=trusted,
                    pending=pending,
                    unavailable=unavailable_by_id.get(id(record), _UNSET),
                )

            plugins = connector_plugins.catalog_rows(
                app,
                [record for record, _ in trusted_records],
                row_fn,
                lambda record: trusted_map.get(id(record), False),
            )
            listed = {row["ref"]: row for row in plugins}
            for record in pending:
                running = listed.get(f"{record.marketplace}/{record.id}")
                waits = personal_state.waits(service.store.view(), record)
                if running is None or waits is None:
                    plugins.append(row_fn(record, trusted=False, pending=True))
                else:  # one plugin file, whose version from before runs
                    running["waiting"] = waits
            return {"plugins": plugins, "default_marketplace_error": ready_error}

        return await _call(build_rows)

    @app.get("/v1/plugins/inspect")
    async def inspect_installed_plugin(
        ref: str, pending: bool = False, skill: str = ""
    ) -> dict[str, Any]:
        """Inspect one exact catalog reference; inspection never changes trust."""
        from clio_agent.gact.external_agents.availability import (  # noqa: PLC0415
            check_acp_availability_async,
            evaluate_static_availability,
        )
        from clio_agent.gact.external_agents.types import (  # noqa: PLC0415
            ExternalAgentAvailability,
            ExternalAgentDeclaration,
        )

        service = plugin_service(app)

        def inspect() -> tuple[
            PluginRecord,
            bool,
            dict[str, Any],
            ExternalAgentAvailability | None,
            ExternalAgentDeclaration | None,
        ]:
            service.ready()
            records = service.store.pending() if pending else service.store.records()
            if not pending:
                records = [*records, *connector_plugins.carrier_records(records)]
            record = next((row for row in records if f"{row.marketplace}/{row.id}" == ref), None)
            if record is None:
                raise StoreError("plugin_not_found", f"Plugin {ref!r} is not installed")
            inspected = record
            if skill:
                found = next((row for row in record.skills if row.id == skill), None)
                if found is None:
                    raise StoreError("skill_not_found", "That skill is not part of this plugin")
                folder = Path(found.path).resolve().parent
                if not folder.is_relative_to(Path(record.root).resolve()):
                    raise ValueError("The skill folder is outside its installed source")
                inspected = replace(record, root=str(folder))
            # The catalog also trusts what CLIO built itself for a connector or a peer.
            is_trusted = service.catalog().trusted(record)
            files = inspect_plugin_files(
                inspected, inherited_root=Path(record.root) if skill else None
            )
            decided, decl = evaluate_static_availability(record, trusted=is_trusted)
            return record, is_trusted, files, decided, decl

        record, is_trusted, files, decided, decl = await _call(inspect)
        if decided is not None:
            unavailable = decided.to_unavailable_dict()
        else:
            assert decl is not None
            unavailable = (await check_acp_availability_async(record, decl)).to_unavailable_dict()
        return {
            "plugin": plugin_row(
                record, trusted=is_trusted, pending=pending, unavailable=unavailable
            ),
            "skill": skill,
            **files,
        }

    @app.get("/v1/plugins/marketplaces")
    async def list_marketplaces() -> dict[str, Any]:
        from clio_agent.plugins.marketplace_updates import marketplace_row_dict  # noqa: PLC0415

        service = plugin_service(app)

        def rows() -> list[dict[str, Any]]:
            service.ready()
            return [
                marketplace_row_dict(name, entry)
                for name, entry in sorted(service.store.marketplaces().items())
            ]

        return {"marketplaces": await _call(rows)}

    @app.get("/v1/plugins/marketplaces/updates")
    async def check_marketplace_updates(name: str = "") -> dict[str, Any]:
        """Check git-backed marketplaces for newer commits without blocking startup."""
        from clio_agent.gact.github_vault import optional_github_vault_token  # noqa: PLC0415
        from clio_agent.plugins.marketplace_updates import check_all_updates  # noqa: PLC0415
        from clio_agent.plugins.sources import github_token_context  # noqa: PLC0415

        service = plugin_service(app)

        def check_updates() -> dict[str, Any]:
            service.ready()
            token = optional_github_vault_token(app)
            with github_token_context(token):
                return check_all_updates(service.store, name=name)

        return await _call(check_updates)

    @app.patch("/v1/plugins/marketplaces/{name}")
    async def update_marketplace_settings(name: str, request: Request) -> dict[str, Any]:
        """Configure a marketplace's followed branch (``ref``) or pin lock (``pinned``)."""
        from clio_agent.plugins.marketplace_updates import configure_marketplace  # noqa: PLC0415

        body = await json_body(request, route="PATCH /v1/plugins/marketplaces/{name}")
        ref = str(body["ref"]) if "ref" in body and body["ref"] is not None else None
        pinned: bool | None = None
        if "pinned" in body and body["pinned"] is not None:
            if not isinstance(body["pinned"], bool):
                raise _error(422, "invalid_request", "pinned must be a boolean")
            pinned = body["pinned"]
        service = plugin_service(app)
        await _call(service.ready)
        row = await _call(configure_marketplace, service.store, name, ref=ref, pinned=pinned)
        return {"marketplace": row}

    @app.post("/v1/plugins/marketplaces/default/retry")
    async def retry_default_marketplace() -> dict[str, Any]:
        """Install the default marketplace again after the boot install failed.

        The retry the ``default_marketplace`` health row offers. ``ready`` is whether the
        default agents are now installed; ``default_marketplace_error`` is the failure
        (``reason``, ``source``, ``message``) when they are still not, else ``None``.
        """
        service = plugin_service(app)
        failed = service.ready_error is not None
        await _call(service.retry_ready)
        if failed and service.ready_error is None:
            await installed_changed()
        return {
            "ready": service.ready_error is None,
            "default_marketplace_error": service.ready_error,
        }

    @app.post("/v1/plugins/marketplaces", status_code=201)
    async def install_marketplace(request: Request) -> dict[str, Any]:
        from clio_agent.gact.github_vault import optional_github_vault_token  # noqa: PLC0415
        from clio_agent.plugins.sources import github_token_context  # noqa: PLC0415

        body = await json_body(request, route="POST /v1/plugins/marketplaces")
        source = str(body.get("source") or "").strip()
        if not source:
            raise _error(422, "invalid_request", "source is required")
        service = plugin_service(app)

        def _do_install() -> dict[str, Any]:
            service.ready()
            token = optional_github_vault_token(app)
            with github_token_context(token):
                return service.store.install(
                    source,
                    ref=str(body.get("ref") or ""),
                    commit=str(body.get("commit") or ""),
                    name=str(body.get("name") or ""),
                )

        summary = await _call(_do_install)
        await installed_changed()
        summary.pop("federated_pins", None)
        return summary

    @app.post("/v1/plugins/marketplaces/{name}/trust")
    async def trust_marketplace(name: str) -> dict[str, Any]:
        summary = await _call(plugin_service(app).store.trust, name)
        await installed_changed()
        return summary

    def named_engine(engine: str, version: str) -> Any:
        """The app's engine as it names it; ``None`` when it does not."""

        from pydantic import ValidationError  # noqa: PLC0415

        from clio_agent.gact.views.contract import ViewEngine  # noqa: PLC0415

        if not engine:
            return None
        try:
            return ViewEngine.model_validate_strings({"name": engine, "version": version})
        except ValidationError as exc:
            raise _error(422, "invalid_request", f"engine: {exc.errors()[0]['msg']}") from exc

    @app.get("/v1/plugins/{name}/review")
    async def review_plugin(
        name: str, plugin: str = "", engine: str = "", engine_version: str = ""
    ) -> dict[str, Any]:
        """What a person reads before trusting ``name`` (a marketplace, or a plugin of the
        private marketplace): read from its installed files. ``plugin`` leaves the other cards
        of a marketplace out; ``engine`` has each card say how well it keeps a page in."""

        named = named_engine(engine, engine_version)
        try:
            return await _call(
                plugin_authoring.installed_review, app, name, plugin=plugin, engine=named
            )
        except LookupError as exc:
            raise _error(404, "plugin_not_installed", f"{name!r} is not installed") from exc

    @app.get("/v1/plugins/questions/{question_id}")
    async def plugin_question(
        question_id: str, engine: str = "", engine_version: str = ""
    ) -> dict[str, Any]:
        """An open question about a plugin, as it is now. ``engine`` and ``engine_version``
        name the app's own, and ``containment`` then says how well it keeps the plugin's
        page in."""

        from clio_agent.gact.authored_trust import find_record  # noqa: PLC0415
        from clio_agent.gact.trust_question import content_of, seen_now  # noqa: PLC0415

        named = named_engine(engine, engine_version)

        def read() -> dict[str, Any] | None:
            row = plugin_questions.answered_row(app, question_id)
            if row is None or row.get("status") != "pending":
                return None
            question = row["tool_call"]["input"]
            record = find_record(app, question["ref"], str(row["session_id"]))
            if record is not None and content_of(record) != question["content"]:
                record = None
            return {
                "permission_id": row["id"],
                "session_id": row["session_id"],
                "question": seen_now(question, record, named, plugin_service(app).store),
            }

        found = await _call(read)
        if found is None:
            raise _error(404, "question_closed", "This question is not open any more.")
        return found

    @app.post("/v1/plugins/questions/{question_id}/review", status_code=202)
    async def review_question(question_id: str) -> dict[str, Any]:
        """Have CLIO read the plugin's code and say what it does; the question stays open."""

        try:
            review = await plugin_review.start_review(app, question_id)
        except plugin_review.ReviewUnavailable as exc:
            status = 404 if exc.code == "question_closed" else 409
            raise _error(status, exc.code, str(exc)) from exc
        return {"question_id": question_id, "review": review.model_dump(mode="json")}

    @app.post("/v1/plugins/marketplaces/{name}/update")
    async def update_marketplace(name: str) -> dict[str, Any]:
        from clio_agent.gact.github_vault import optional_github_vault_token  # noqa: PLC0415
        from clio_agent.plugins.sources import github_token_context  # noqa: PLC0415

        service = plugin_service(app)

        def _do_update() -> dict[str, Any]:
            service.ready()
            token = optional_github_vault_token(app)
            with github_token_context(token):
                return service.store.update(name)

        summary = await _call(_do_update)
        if summary.get("updated", True) or summary.get("restored"):
            await installed_changed()
        summary.pop("federated_pins", None)
        return summary

    @app.delete("/v1/plugins/marketplaces/{name}")
    async def uninstall_marketplace(name: str) -> dict[str, Any]:
        deps.guard_direct_destructive_action(
            app,
            tool_name="gact.plugin.marketplace.delete",
            args={"marketplace": name},
            summary=f"uninstall marketplace {name}",
            reason="user_requested_marketplace_uninstall",
        )
        try:
            removed = await _call(plugin_service(app).store.uninstall, name)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, Mapping) else {}
            err = detail.get("error") if isinstance(detail, Mapping) else {}
            if isinstance(err, Mapping) and err.get("error") == "marketplace_files_not_removed":
                # The state changed even when a downloaded folder could not be deleted.
                await installed_changed()
            raise
        await installed_changed()
        return {"uninstalled": name, "removed": removed}

    @app.post("/v1/plugins/check")
    async def check_plugins(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/plugins/check")
        path = str(body.get("path") or "").strip()
        installed = str(body.get("installed") or "").strip()
        if not path and not installed:
            raise _error(422, "invalid_request", "path or installed is required")
        service = plugin_service(app)
        # A folder named over HTTP is no one's trust decision, and nothing of it runs.
        report = await _call(
            check,
            Path(path).expanduser() if path else None,
            installed=installed,
            service=service,
        )
        return {**report.to_dict(), "ok": report.ok, "text": report.render()}

    # ------------------------------------------------------------ agents
    @app.get("/v1/agents")
    async def list_agents() -> dict[str, Any]:
        service = plugin_service(app)
        entries = await _call(service.agents)
        return {"agents": [entry.to_dict() for entry in entries]}

    @app.get("/v1/agents/resolve")
    async def resolve_agent_preview(
        request: Request, ref: str = "", conversation_mode: str | None = None
    ) -> dict[str, Any]:
        """Resolve an agent with an optional delta (``?add=..&remove=..``) without pinning."""

        from clio_agent.gact.agents.resolution import default_conversation_mode  # noqa: PLC0415
        from clio_agent.plugins.modes import parse_conversation_mode  # noqa: PLC0415

        mode = (
            await _call(parse_conversation_mode, conversation_mode)
            if conversation_mode is not None and conversation_mode != ""
            else default_conversation_mode(app)
        )
        service = plugin_service(app)
        resolution = await _call(
            service.resolve, ref, delta=_query_delta(request), mode=mode, pin=False
        )
        return resolution_view(resolution)

    @app.post("/v1/agents/preview-removal")
    async def preview_removal(request: Request) -> dict[str, Any]:
        from clio_agent.gact.agents.resolution import default_conversation_mode  # noqa: PLC0415
        from clio_agent.plugins.modes import parse_conversation_mode  # noqa: PLC0415

        body = await json_body(request, route="POST /v1/agents/preview-removal")
        plugin = str(body.get("plugin") or "").strip()
        if not plugin:
            raise _error(422, "invalid_request", "plugin is required")
        raw_mode = body.get("conversation_mode")
        mode = (
            await _call(parse_conversation_mode, raw_mode)
            if raw_mode is not None and raw_mode != ""
            else default_conversation_mode(app)
        )
        delta = await _call(_delta_from, body.get("delta") or {})
        return await _call(
            plugin_service(app).preview_removal,
            str(body.get("ref") or ""),
            plugin,
            delta=delta,
            mode=mode,
        )

    @app.post("/v1/agents/user", status_code=201)
    async def save_user_agent(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/agents/user")
        agent_id = str(body.get("id") or "").strip()
        extends = str(body.get("extends") or "").strip()
        if not agent_id or not extends:
            raise _error(422, "invalid_request", "id and extends are required")
        create_only = body.get("create_only", False)
        if not isinstance(create_only, bool):
            raise _error(422, "invalid_request", "create_only must be a boolean")
        delta = await _call(_delta_from, body)
        entry = await _call(
            plugin_service(app).save_user_agent,
            agent_id,
            extends=extends,
            add=list(delta.add),
            remove=list(delta.remove),
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            create_only=create_only,
        )
        return entry.to_dict()

    @app.put("/v1/agents/script")
    async def save_script_agent(request: Request) -> dict[str, Any]:
        """Store the agent a script defined (its ``Agent.spec()``) as ``script/<id>``.

        The answer is the agent's row, with ``left_out``: the plugins that go because they
        require one the class drops, and those the agent was defined with before that have
        left the server since, each with its ``reason``."""

        from clio_agent.plugins.script_agents import save_script_agent  # noqa: PLC0415

        body = await json_body(request, route="PUT /v1/agents/script")
        entry, left_out = await _call(save_script_agent, plugin_service(app), body)
        return {**entry.to_dict(), "left_out": left_out}

    @app.delete("/v1/agents/script/{agent_id}")
    async def delete_script_agent(agent_id: str) -> dict[str, Any]:
        from clio_agent.plugins.script_agents import delete_script_agent  # noqa: PLC0415

        deps.guard_direct_destructive_action(
            app,
            tool_name="gact.agent.script.delete",
            args={"agent_id": agent_id},
            summary=f"delete script agent {agent_id}",
            reason="user_requested_script_agent_delete",
        )
        if not await _call(delete_script_agent, plugin_service(app).store, agent_id):
            raise _error(404, "script_agent_not_found", f"no script agent {agent_id!r}")
        return {"deleted": f"script/{agent_id}"}

    @app.delete("/v1/agents/user/{agent_id}")
    async def delete_user_agent(agent_id: str) -> dict[str, Any]:
        deps.guard_direct_destructive_action(
            app,
            tool_name="gact.agent.user.delete",
            args={"agent_id": agent_id},
            summary=f"delete user agent {agent_id}",
            reason="user_requested_user_agent_delete",
        )
        await _call(plugin_service(app).store.delete_user_agent, agent_id)
        return {"deleted": f"user/{agent_id}"}

    # ----------------------------------------------------- session agent
    def _session_or_404(sid: str) -> Any:
        sess = app.state.sessions.get(sid)
        if sess is None:
            raise _error(404, "not_found", f"session not found: {sid}", session_id=sid)
        return sess

    @app.get("/v1/sessions/{sid}/agent")
    async def get_session_agent(sid: str, exact: bool = False) -> dict[str, Any]:
        sess = _session_or_404(sid)
        resolution = await _call(session_resolution, app, sid)
        metadata = sess.metadata if isinstance(sess.metadata, Mapping) else {}
        view = resolution_view(resolution)
        # The tools this session runs with: memory policy withholds some, each with a reason.
        withheld = await _call(session_withheld_tools, app, sid, view["tool_names"])
        view["tool_names"] = [name for name in view["tool_names"] if name not in withheld]
        delegated = session_is_delegated(app, sid)
        text = final_prompt_text(
            view["prompt"]["text"],
            resolution.prompt,
            view["tool_names"],
            delegated=delegated,
            provider=session_provider_id(app, sid),
            model=session_model_id(app, sid),
        )
        view["prompt"] = {**view["prompt"], "text": text}
        view["session_scope"] = "delegated" if delegated else "root"
        from clio_agent.gact.agents.resolution import session_conversation_mode  # noqa: PLC0415

        body = {
            "session_id": sid,
            "conversation_mode": session_conversation_mode(app, sid),
            "delta": session_delta(app, sid).to_dict(),
            "subagent": bool(metadata.get(SUBAGENT_KEY)),
            "resolution": view,
            "withheld_tools": [{"name": k, "reason": v} for k, v in withheld.items()],
            "prompt_basis": await _call(prompt_basis.basis_view, app, sid, resolution),
        }
        if exact:
            # What the model was last sent in this session, as the provider saw it.
            body["exact"] = await _call(
                sent_prompt.exact_view,
                sid,
                tool_plugins={row["name"]: row.get("plugin", "") for row in resolution.tools},
                server_plugins={
                    name: str(row.get("plugin", "")) for name, row in resolution.mcp_servers.items()
                },
            )
        return body

    @app.patch("/v1/sessions/{sid}/agent")
    async def patch_session_agent(sid: str, request: Request) -> dict[str, Any]:
        """Change the session's agent or its live delta, then pin the new resolution.

        ``{"ref": ..., "add": [...], "remove": [...], "apply": ...}``. ``add``/``remove``
        replace the session's delta (the + menu sends the whole delta). ``apply``
        says how the change reaches the model (:mod:`~clio_agent.gact.agents.
        prompt_basis`): ``now`` (default), ``compact`` or ``note``.
        """

        from clio_agent.gact.agents.resolution import session_conversation_mode  # noqa: PLC0415
        from clio_agent.gact.events import Event  # noqa: PLC0415
        from clio_agent.gact.types import Session  # noqa: PLC0415
        from clio_agent.plugins.modes import parse_conversation_mode  # noqa: PLC0415

        sess = _session_or_404(sid)
        body = await json_body(request, route="PATCH /v1/sessions/{sid}/agent")
        apply = str(body.get("apply") or "now")
        if apply not in prompt_basis.APPLY_MODES:
            raise _error(422, "invalid_request", f"apply must be one of {prompt_basis.APPLY_MODES}")
        ref = str(body.get("ref") or "").strip() or None
        prior_mode = session_conversation_mode(app, sid)
        conversation_mode = (
            await _call(parse_conversation_mode, body["conversation_mode"])
            if "conversation_mode" in body and body["conversation_mode"] is not None
            else None
        )
        delta = (
            await _call(_delta_from, body)
            if "add" in body or "remove" in body
            else session_delta(app, sid)
        )
        previous = str((sess.metadata or {}).get(AGENT_RESOLUTION_KEY) or "")
        resolution = await _call(
            pin_session_agent,
            app,
            sid,
            ref=ref,
            delta=delta,
            conversation_mode=conversation_mode,
        )
        compaction: dict[str, Any] | None = None
        if apply == "now":
            await _call(prompt_basis.settle_basis, app, sid)
        else:
            await _call(prompt_basis.hold_basis, app, sid, previous)
        if apply == "compact":
            compaction = await _compact_for_change(app, sid)
        # The new agent may bring plugin servers: prepare them before its next turn.
        session_warmup.start_session_warmup(app, sid, trigger="agent_changed")
        # An open plugin tab watches its server as mounted now (a re-add is a new process).
        from clio_agent.gact import offer_detached  # noqa: PLC0415
        from clio_agent.gact.plugin_tabs import session_agent_changed  # noqa: PLC0415
        from clio_agent.gact.plugin_update_follow import announce  # noqa: PLC0415

        session_agent_changed(app, sid)
        await _call(announce, app, sid, previous, resolution)
        await _call(offer_detached.restore_pending_safely, app, sid, publish_pruned=True)
        sess = app.state.sessions.get(sid)
        current_mode = session_conversation_mode(app, sid)
        if sess is not None and current_mode != prior_mode:
            app.state.bus.publish(
                Event(
                    type="session.updated",
                    session_id=sid,
                    payload=Session(**sess.to_wire()).model_dump(exclude_none=True),
                )
            )
        metadata = sess.metadata if sess is not None and isinstance(sess.metadata, Mapping) else {}
        return {
            "session_id": sid,
            "conversation_mode": current_mode,
            "delta": dict(metadata.get(AGENT_DELTA_KEY) or {}),
            "subagent": False,
            "resolution": resolution_view(resolution),
            "prompt_basis": await _call(prompt_basis.basis_view, app, sid, resolution),
            **({"compaction": compaction} if compaction is not None else {}),
        }
