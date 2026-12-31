"""Capability-bound MCP Apps 2026-01-26 host boundary.

The ordinary agent result remains the legacy text projection. Full FastMCP
``CallToolResult`` values (including private ``_meta``) enter this module only
through a dedicated observer and are retained in a bounded, session-local
registry. The transcript carries an opaque ``mcp_app`` capability reference;
the model and durable tool telemetry never receive private app metadata.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact import context as gact_context
from clio_agent.gact import mcp_app_fleet, tool_host, view_call_cancel, view_call_transcript
from clio_agent.gact.mcp_app_cleanup import app_closed
from clio_agent.gact.mcp_app_fleet import MCP_APP_SERVER_STOPPED, server_stopped
from clio_agent.gact.mcp_app_label import view_label
from clio_agent.gact.mcp_app_observer_reasons import (
    record_observer_skip as _record_observer_skip,
)
from clio_agent.gact.mcp_app_observer_reasons import (
    recorded_mcp_app_observer_skips as recorded_mcp_app_observer_skips,
)
from clio_agent.gact.mcp_app_reopen_declaration import split_reopen_declaration
from clio_agent.gact.mcp_app_same_view import adopt, publish_shown, retire_replaced, same_view
from clio_agent.gact.mcp_app_sandbox import (
    _SANDBOX_DOCUMENT,
    _csp_header,
    _host_origin,
    _request_origin,
    _safe_sources,
    _sandbox_url,
)
from clio_agent.gact.mcp_app_service_declaration import (
    ViewService,
    split_service_declaration,
)
from clio_agent.gact.runtime.globals import (
    _gact_app_context,
    _resolve_tool_session,
    _tool_session_context,
)
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Part
from clio_agent.tools import call_origin, view_only_results
from clio_agent.tools.mcp_extension_registry import (
    MCP_APP_MIME_TYPE as MCP_APP_MIME_TYPE,
)
from clio_agent.tools.mcp_extension_registry import MCP_APPS_PROTOCOL_REVISION
from clio_agent.tools.mcp_results import (
    call_tool_result_to_observer as _call_tool_result_to_observer,
)
from clio_agent.tools.mcp_runtime import wire_value

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


_MAX_PRIVATE_RESULT_BYTES = 1024 * 1024

logger = logging.getLogger(__name__)

DISPLAY_MODES = ("inline", "fullscreen")


def registry_limit() -> int:
    """How many unpinned (inline) App records the process keeps at once (MA6).

    Config: ``gact.mcp_apps.registry_limit`` / ``CLIO_MCP_APP_REGISTRY_LIMIT``
    (default 64). Records pinned by a tab or an A2UI surface are not counted.
    """

    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "gact.mcp_apps.registry_limit",
        env="CLIO_MCP_APP_REGISTRY_LIMIT",
        default=64,
        cast=conf.as_int,
    )


def registry_ttl_s() -> float:
    """Idle seconds after which an unpinned (inline) App record expires (MA6).

    Config: ``gact.mcp_apps.registry_ttl_s`` / ``CLIO_MCP_APP_REGISTRY_TTL_S``
    (default 3600). A pinned record and a record with a declared cleanup tool
    never expire: no timer runs on a view the person has open (rule 6).
    """

    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "gact.mcp_apps.registry_ttl_s",
        env="CLIO_MCP_APP_REGISTRY_TTL_S",
        default=3600.0,
        cast=conf.as_float,
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` as a mapping when possible."""

    if isinstance(value, Mapping):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        dumped = dump(by_alias=True, exclude_none=True)
        if isinstance(dumped, Mapping):
            return dumped
    return {}


def _tool_ui(tool: Any) -> dict[str, Any]:
    """Extract stable nested MCP Apps tool metadata."""

    tool_map = _mapping(tool)
    meta = (
        getattr(tool, "meta", None)
        or getattr(tool, "_meta", None)
        or tool_map.get("_meta")
        or tool_map.get("meta")
    )
    meta_map = _mapping(meta)
    ui = _mapping(meta_map.get("ui"))
    if ui:
        return dict(ui)
    flat = meta_map.get("ui/resourceUri")
    return {"resourceUri": flat} if isinstance(flat, str) else {}


def _resource_uri(tool: Any) -> str:
    """Return a validated ``ui://`` resource URI from a tool definition."""

    uri = _tool_ui(tool).get("resourceUri")
    return str(uri) if isinstance(uri, str) and uri.startswith("ui://") else ""


def _tool_visible_to_app(tool: Any) -> bool:
    """Return whether an MCP tool is callable by its bound App."""

    visibility = _tool_ui(tool).get("visibility")
    if not isinstance(visibility, Sequence) or isinstance(visibility, (str, bytes)):
        return True
    return "app" in {str(item) for item in visibility}


def call_tool_result_to_wire(result: Any) -> dict[str, Any]:
    """Serialize a full FastMCP CallToolResult using stable MCP field names."""

    dumped = dict(_mapping(result))
    content = getattr(result, "content", dumped.get("content", [])) or []
    structured = getattr(
        result,
        "structured_content",
        dumped.get("structuredContent", dumped.get("structured_content")),
    )
    meta = getattr(result, "meta", dumped.get("_meta", dumped.get("meta")))
    is_error = getattr(result, "is_error", dumped.get("isError", dumped.get("is_error", False)))

    wire = {str(key): wire_value(value, mode="mcp_apps") for key, value in dumped.items()}
    wire.pop("structured_content", None)
    wire.pop("is_error", None)
    wire.pop("meta", None)
    wire["content"] = wire_value(content, mode="mcp_apps")
    if structured is not None:
        wire["structuredContent"] = wire_value(structured, mode="mcp_apps")
    if meta is not None:
        wire["_meta"] = wire_value(meta, mode="mcp_apps")
    if is_error:
        wire["isError"] = True
    return wire


def call_tool_result_to_observer(result: Any) -> dict[str, Any]:
    """Return the public MCP result fields safe for ordinary tool telemetry.

    MCP Apps may carry private ``_meta`` capability data.  The ordinary tool
    observer needs exact public ``structuredContent`` for durable execution
    evidence, but must never receive that private metadata.
    """

    return _call_tool_result_to_observer(result)


def read_resource_result_to_wire(result: Any) -> dict[str, Any]:
    """Serialize FastMCP's list-or-result resource response shape."""

    if isinstance(result, Sequence) and not isinstance(result, (str, bytes, bytearray)):
        contents = list(result)
    else:
        dumped = _mapping(result)
        contents = getattr(result, "contents", dumped.get("contents", [])) or []
    return {"contents": wire_value(contents, mode="mcp_apps")}


def _content_meta(content: Mapping[str, Any]) -> dict[str, Any]:
    meta = _mapping(content.get("_meta") or content.get("meta"))
    return dict(_mapping(meta.get("ui")))


def _resource_payload(result: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Return validated app HTML plus CSP and permissions metadata."""

    wire = read_resource_result_to_wire(result)
    contents = wire.get("contents")
    if not isinstance(contents, list) or len(contents) != 1:
        raise ValueError("MCP App resource must return exactly one content item")
    content = contents[0]
    if not isinstance(content, Mapping):
        raise ValueError("MCP App resource content must be an object")
    mime = str(content.get("mimeType") or content.get("mime_type") or "")
    if mime != MCP_APP_MIME_TYPE:
        raise ValueError(f"MCP App resource has unsupported MIME type {mime!r}")
    text = content.get("text")
    if not isinstance(text, str):
        raise ValueError("MCP App resource must contain text HTML")
    ui = _content_meta(content)
    csp = dict(_mapping(ui.get("csp")))
    permissions = dict(_mapping(ui.get("permissions")))
    return text, csp, permissions


def _private_cleanup(result_wire: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Extract an optional namespaced cleanup call from private result metadata."""

    meta = _mapping(result_wire.get("_meta"))
    for value in meta.values():
        namespace_meta = _mapping(value)
        cleanup = _mapping(namespace_meta.get("cleanup"))
        tool = cleanup.get("tool")
        arguments = cleanup.get("arguments", cleanup.get("args", {}))
        if isinstance(tool, str) and tool.strip() and isinstance(arguments, Mapping):
            return tool.strip(), dict(arguments)
    return None


@dataclass
class MCPAppRecord:
    """One private, session-bound MCP App instance."""

    app_instance_id: str
    data_ref: str
    session_id: str
    source_namespace: str | None
    tool_name: str
    resource_uri: str
    tool_input: dict[str, Any]
    tool_result: dict[str, Any]
    cleanup: tuple[str, dict[str, Any]] | None
    created_at: float = field(default_factory=time.monotonic)
    last_access: float = field(default_factory=time.monotonic)
    html: str | None = None
    csp: dict[str, Any] = field(default_factory=dict)
    permissions: dict[str, Any] = field(default_factory=dict)
    service: ViewService | None = None  # MA23: taken off tool_result at admission
    #: The arguments the server declared for reopening (MA19), and why one was refused.
    reopen_arguments: dict[str, Any] | None = None
    reopen_reason: str = ""
    #: ``inline`` (the card) or ``fullscreen`` (a workbench tab), MA1/MA4.
    display_mode: str = "inline"
    #: Mounted in a visible A2UI surface (MA5); set through ``PUT …/pin``.
    surface_pinned: bool = False
    #: Weak reference to the fleet whose server opened the view (``mcp_app_fleet``).
    fleet: Any = None
    #: That fleet's start of the namespace's server when the view opened (MI1).
    instance_generation: int = 0

    @property
    def pinned(self) -> bool:
        """A record in a tab or a surface is neither expired nor counted (MA6)."""

        return self.display_mode == "fullscreen" or self.surface_pinned


class MCPAppAdmissionError(RuntimeError):
    """An App result that cannot be exposed but may still require cleanup."""

    def __init__(self, message: str, record: MCPAppRecord) -> None:
        super().__init__(message)
        self.record = record


class MCPAppRegistry:
    """Bounded active-App registry plus a lossless cleanup ownership ledger."""

    def __init__(self, *, limit: int | None = None, ttl_s: float | None = None) -> None:
        self.limit = registry_limit() if limit is None else limit
        self.ttl_s = registry_ttl_s() if ttl_s is None else ttl_s
        self._records: OrderedDict[str, MCPAppRecord] = OrderedDict()
        self._cleanup_records: OrderedDict[str, MCPAppRecord] = OrderedDict()
        self._closing_records: dict[str, MCPAppRecord] = {}
        self._lock = threading.RLock()
        #: Told of every record that leaves (``mcp_app_cleanup.app_closed``): its view's
        #: tools are withdrawn and what waits on it is answered, then the UI shows the app
        #: ended instead of keeping a dead frame.
        self.on_closed: Callable[[MCPAppRecord, str], None] | None = None
        #: Optional predicate: True keeps a record from idle TTL eviction (e.g. live run/service).
        self.is_live: Callable[[MCPAppRecord], bool] | None = None

    def _closed(self, record: MCPAppRecord | None, reason: str) -> None:
        if record is not None and self.on_closed is not None:
            try:
                self.on_closed(record, reason)
            except Exception:  # noqa: BLE001 - typed; a notice never blocks a close
                logger.exception("mcp_app_close_notice_failed reason=%s", reason)
        if record is not None:
            mcp_app_fleet.views_left()  # a superseded server it drew may retire now

    def register(
        self,
        *,
        session_id: str,
        source_namespace: str | None,
        tool_name: str,
        resource_uri: str,
        tool_input: Mapping[str, Any],
        tool_result: Mapping[str, Any],
        display_mode: str = "inline",
        on_same_view: Callable[[MCPAppRecord], None] | None = None,
    ) -> MCPAppRecord:
        """Store one private result after enforcing size and count bounds.

        With ``on_same_view``, a result of a view already open in a live app is that
        app (:mod:`.mcp_app_same_view`): it is refreshed, returned and passed to it.
        """

        namespace = source_namespace.strip() if isinstance(source_namespace, str) else ""
        tool_result, service = split_service_declaration(tool_result)
        tool_result, reopen_arguments, reopen_reason = split_reopen_declaration(tool_result)
        encoded = json.dumps(tool_result, sort_keys=True, default=str).encode("utf-8")
        record = MCPAppRecord(
            app_instance_id=secrets.token_urlsafe(18),
            data_ref=secrets.token_urlsafe(32),
            session_id=session_id,
            source_namespace=namespace or None,
            tool_name=tool_name,
            resource_uri=resource_uri,
            tool_input=dict(tool_input),
            tool_result=dict(tool_result),
            cleanup=_private_cleanup(tool_result),
            service=service,
            reopen_arguments=reopen_arguments,
            reopen_reason=reopen_reason,
            display_mode=display_mode if display_mode in DISPLAY_MODES else "inline",
        )
        with self._lock:
            self._expire_locked()
            same = same_view(self._records.values(), record) if on_same_view else None
            if same is not None and on_same_view is not None:
                adopt(same, record)
                self._records.move_to_end(same.app_instance_id)
                on_same_view(same)
                return same
            rejection: str | None = None
            if not namespace:
                rejection = "MCP App result has no exact originating server namespace"
            elif len(encoded) > _MAX_PRIVATE_RESULT_BYTES:
                rejection = "MCP App private result exceeds the 1 MiB admission limit"
            elif not record.pinned and self._unpinned_count_locked() >= self.limit:
                rejection = f"MCP App active-instance limit ({self.limit}) has been reached"
            if rejection is not None:
                # The remote tool has already succeeded. Never silently discard
                # ownership metadata for a resource-bearing result: retain the
                # minimum cleanup identity until cleanup succeeds. Full private
                # payload bytes are not retained for a rejected UI admission.
                if record.cleanup is not None:
                    record.tool_input = {}
                    record.tool_result = {}
                    self._cleanup_records[record.app_instance_id] = record
                raise MCPAppAdmissionError(rejection, record)
            self._records[record.app_instance_id] = record
            if on_same_view:
                retire_replaced(self._records, record, self._closed)
        return record

    def get(self, session_id: str, app_instance_id: str, data_ref: str) -> MCPAppRecord:
        """Resolve one record only when every capability binding matches."""

        with self._lock:
            self._expire_locked()
            record = self._records.get(app_instance_id)
            if (
                record is None
                or record.session_id != session_id
                or not secrets.compare_digest(record.data_ref, data_ref)
            ):
                raise KeyError(app_instance_id)
            record.last_access = time.monotonic()
            self._records.move_to_end(app_instance_id)
            return record

    def set_display_mode(
        self, session_id: str, app_instance_id: str, data_ref: str, mode: str
    ) -> MCPAppRecord:
        """Record where the App's one frame is (MA4); ``fullscreen`` pins it (MA6)."""

        if mode not in DISPLAY_MODES:
            raise ValueError(f"display mode must be one of {', '.join(DISPLAY_MODES)}")
        with self._lock:
            record = self.get(session_id, app_instance_id, data_ref)
            record.display_mode = mode
            return record

    def set_surface_pinned(
        self, session_id: str, app_instance_id: str, data_ref: str, pinned: bool
    ) -> MCPAppRecord:
        """Pin or unpin a record mounted in an A2UI surface (MA5/MA6)."""

        with self._lock:
            record = self.get(session_id, app_instance_id, data_ref)
            record.surface_pinned = bool(pinned)
            return record

    def _unpinned_count_locked(self) -> int:
        return sum(1 for record in self._records.values() if not record.pinned)

    def remove(self, app_instance_id: str, *, reason: str = "closed") -> MCPAppRecord | None:
        """Remove and return an App record."""

        with self._lock:
            record = self._records.pop(app_instance_id, None)
            record = record or self._cleanup_records.pop(app_instance_id, None)
            self._closed(record, reason)
            return record

    def claim_close(self, session_id: str, app_instance_id: str, data_ref: str) -> MCPAppRecord:
        """Atomically reserve one capability for exactly one cleanup attempt."""

        with self._lock:
            self._expire_locked()
            record = self._records.get(app_instance_id)
            if (
                record is None
                or record.session_id != session_id
                or not secrets.compare_digest(record.data_ref, data_ref)
            ):
                raise KeyError(app_instance_id)
            self._records.pop(app_instance_id)
            self._closing_records[app_instance_id] = record
            self._closed(record, "closed")
            return record

    def finish_close(self, app_instance_id: str) -> None:
        """Forget a successfully cleaned capability."""

        with self._lock:
            finished = self._closing_records.pop(app_instance_id, None)
        if finished is not None:
            mcp_app_fleet.views_left()

    def restore_close(self, record: MCPAppRecord) -> None:
        """Make a failed cleanup retriable without losing its ownership identity."""

        with self._lock:
            self._closing_records.pop(record.app_instance_id, None)
            self._records[record.app_instance_id] = record

    def drop_session(self, session_id: str) -> list[MCPAppRecord]:
        """Remove every App record owned by ``session_id``."""

        with self._lock:
            removed = [
                record
                for records in (self._records, self._cleanup_records)
                for record in records.values()
                if record.session_id == session_id
            ]
            for record in removed:
                self._records.pop(record.app_instance_id, None)
                self._cleanup_records.pop(record.app_instance_id, None)
                self._closed(record, "session_ended")
            return removed

    def records_for_session(self, session_id: str) -> list[MCPAppRecord]:
        """Return the live App records owned by ``session_id``."""

        with self._lock:
            self._expire_locked()
            return [
                record
                for records in (self._records, self._cleanup_records)
                for record in records.values()
                if record.session_id == session_id
            ]

    def all_records(self) -> list[MCPAppRecord]:
        """Return every live App record currently open across all sessions."""

        with self._lock:
            self._expire_locked()
            return list(self._records.values())

    def session_ids(self) -> list[str]:
        """Return every session with an active or cleanup-only App record."""

        with self._lock:
            self._expire_locked()
            return list(
                dict.fromkeys(
                    record.session_id
                    for records in (self._records, self._cleanup_records)
                    for record in records.values()
                )
            )

    def _expire_locked(self) -> None:
        deadline = time.monotonic() - self.ttl_s
        # A cleanup-bearing record represents an owned remote attachment. It
        # cannot be TTL-evicted because doing so would discard the only cleanup
        # identity. A pinned record is a view the person has open in a tab or a
        # surface (MA6, rule 6). Other records may expire normally.
        expired = [
            key
            for key, record in self._records.items()
            if record.cleanup is None
            and not record.pinned
            and record.last_access < deadline
            and not (self.is_live is not None and self.is_live(record))
        ]
        # A view whose server's fleet was closed is not live: Reopen replays it (MA19).
        stopped = [key for key, record in self._records.items() if server_stopped(record)]
        for key in stopped:
            logger.warning("%s app_instance_id=%s", MCP_APP_SERVER_STOPPED, key)
        for key, reason in (
            *((k, "expired") for k in expired),
            *((k, "server_stopped") for k in stopped),
        ):
            self._closed(self._records.pop(key, None), reason)

    def sweep(self) -> None:
        """Close now what is no longer live (expired, or its server stopped)."""
        with self._lock:
            self._expire_locked()


def _not_found() -> HTTPException:
    """Return a non-oracular capability lookup error."""

    return HTTPException(
        status_code=404,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="not_found",
                message="MCP App instance not found",
                recoverable=False,
            )
        ).model_dump(exclude_none=True),
    )


def _registry(app: FastAPI) -> MCPAppRegistry:
    registry = getattr(app.state, "mcp_app_registry", None)
    if not isinstance(registry, MCPAppRegistry):
        registry = MCPAppRegistry()
        app.state.mcp_app_registry = registry
    if registry.on_closed is None:
        from clio_agent.gact.mcp_app_context import view_kept_alive  # noqa: PLC0415

        registry.on_closed = lambda record, reason: app_closed(app, record, reason)
        registry.is_live = lambda record: view_kept_alive(app, record)
        mcp_app_fleet.watch_views(registry)
    return registry


def _make_mcp_app_observer(app: FastAPI):
    """Build the raw-result observer installed beside durable telemetry."""

    def observe(
        name: str,
        args: Mapping[str, Any],
        tool: Any,
        raw_result: Any,
        source_namespace: str | None,
    ) -> None:
        from clio_agent.gact import mcp_app_served_address, result_views  # noqa: PLC0415

        result_views.show(app, name, call_tool_result_to_wire(raw_result).get("structuredContent"))
        mcp_app_served_address.note(app, source_namespace, call_tool_result_to_wire(raw_result))
        uri = _resource_uri(tool)
        if not uri:
            _record_observer_skip(
                "mcp_app_skipped_no_resource_uri",
                tool=name,
                source_namespace=source_namespace or "",
            )
            return
        if view_only_results.active() is not None:
            _record_observer_skip("mcp_app_skipped_view_only_call", tool=name)
            return
        result_wire = call_tool_result_to_wire(raw_result)
        if result_wire.get("isError") is True:
            _record_observer_skip(
                "mcp_app_skipped_error_result",
                tool=name,
                source_namespace=source_namespace or "",
            )
            return
        sid, _session = _resolve_tool_session(app)
        if not sid:
            _record_observer_skip(
                "mcp_app_skipped_no_session",
                tool=name,
                source_namespace=source_namespace or "",
            )
            return
        from clio_agent.gact.mcp_app_calls import (  # noqa: PLC0415
            record_opening_call,
            replaying,
        )
        from clio_agent.tools.task_call_context import server_arguments  # noqa: PLC0415

        shown: list[MCPAppRecord] = []
        try:
            record = _registry(app).register(
                session_id=sid,
                source_namespace=source_namespace,
                tool_name=name,
                resource_uri=uri,
                # The view gets, and a reopen replays, what the server took.
                tool_input=server_arguments(args),
                tool_result=result_wire,
                on_same_view=None if replaying() else shown.append,
            )
        except MCPAppAdmissionError as exc:
            _schedule_rejected_cleanup(app, exc.record)
            raise
        from clio_agent.gact import mcp_app_view_grants  # noqa: PLC0415

        # A person's allow of this call holds for replaying the view it opened.
        replays = [record.tool_input]
        if record.reopen_arguments is not None:
            replays.append(record.reopen_arguments)
        mcp_app_view_grants.record(app, sid, name, replays)
        from clio_agent.gact.mcp_app_closed_views import capture_image_blocks  # noqa: PLC0415

        capture_image_blocks(
            app, sid, record.app_instance_id, result_wire.get("content"), source="tool_result"
        )
        if shown:
            publish_shown(app, record)  # the view is open already: no second card or tab
            return
        from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
            retire_auto_views_for_agent_view,
        )

        retire_auto_views_for_agent_view(app, record)
        mcp_app_fleet.admitted(app, record)  # which fleet's server draws it

        if record_opening_call(app, sid, record, tool):
            return  # a person's reopen mounts its own part (MA19)

        # Import lazily to preserve the tools <- runtime <- gact direction and
        # avoid a module cycle during gact startup.
        from clio_agent.gact.tool_observer import (  # noqa: PLC0415
            _agent_tool_owner,
            _append_live_assistant_part,
        )

        _public, owner = _agent_tool_owner(app, name)
        _append_live_assistant_part(
            app,
            sid,
            Part(
                id=f"mcp_app_{record.app_instance_id}",
                type="mcp_app",
                agent_id=owner,
                app_instance_id=record.app_instance_id,
                resource_uri=record.resource_uri,
                source_server=record.source_namespace or "",
                tool_name=record.tool_name,
                data_ref=record.data_ref,
                mime_type=MCP_APP_MIME_TYPE,
                display_mode=record.display_mode,
                title=view_label(
                    record.source_namespace, tool, record.tool_input, tool_name=record.tool_name
                ),
                metadata={"stream_source": "live", "protocol": MCP_APPS_PROTOCOL_REVISION},
            ),
        )

    observe._clio_app = app  # type: ignore[attr-defined]
    return observe


def install_mcp_app_runtime(app: FastAPI) -> None:
    """Install the per-app registry and private raw-result observer (idempotent)."""

    _registry(app)
    if getattr(app.state, "pending_mcp_app_observer", None) is None:
        app.state.pending_mcp_app_observer = _make_mcp_app_observer(app)


def mcp_app_observer(app: FastAPI) -> Callable[..., Any]:
    """Return the app's MCP App observer, installing the runtime on first use.

    The ``mcp`` route group mounts lazily, so a tool call can complete before it
    does; the observer must exist then too or the call's view is lost.
    """

    install_mcp_app_runtime(app)
    return app.state.pending_mcp_app_observer


def _bound_executor(app: FastAPI, sid: str, record: Any = None) -> Any:
    agent = tool_host.fleet_host(app)  # the agent, or the host built before any model
    if agent is None:
        raise RuntimeError("the tool service has not started yet")
    # A view's own call goes to the fleet whose server drew it, even after its
    # conversation moved to another fleet (a connector value change, take 1s gap 15).
    executor = mcp_app_fleet.drawing_fleet(record) if record is not None else None
    if executor is None:
        from clio_agent.gact import plugin_page_fleet  # noqa: PLC0415

        executor = plugin_page_fleet.borrowed_executor(app, sid, agent)
    if executor is None:
        resolver = getattr(agent, "_active_tool_executor", None)
        executor = resolver() if callable(resolver) else getattr(agent, "tool_executor", None)
    if executor is None:
        raise RuntimeError("agent tool executor is not available")
    # #1201: surface any recorded era downgrade for this executor's servers
    # into the session's semantic-event trace.
    from clio_agent.gact.mcp_connection_observability import (  # noqa: PLC0415
        emit_downgrade_events_for_executor,
    )

    emit_downgrade_events_for_executor(app, sid, executor)
    return executor


async def _run_bound(
    app: FastAPI,
    sid: str,
    operation: Any,
    *,
    request: Any = None,
    record: Any = None,
    join_host_start: bool = False,
    page: bool = False,
) -> Any:
    """Run a blocking executor operation in the exact session context.

    With ``record`` (a view's own call) the operation runs on the fleet whose
    server drew that view while it lives (:func:`mcp_app_fleet.drawing_fleet`).
    A view's call arrives outside any turn, so the session is bound as the turn
    session too: an external server's call is then owned by the session's latest
    assignment, as the call that opened the view was. A session that never ran a
    turn has none, so the call records a settled one first
    (:mod:`.assignment_anchor`). With no turn there is no
    Cancel, so the call is bound to ``request`` instead (:mod:`.view_call_cancel`).
    Before the session's first turn after a restart, the host is built from the
    session's own model first, as that turn would build it. ``page``: a person's call on a
    plugin's page, whose rows are always a message of their own.
    """

    from clio_agent.gact.session_host_agent import ensure_session_host  # noqa: PLC0415

    if join_host_start and tool_host.fleet_host(app) is None:
        # A cold host belongs to the app. Do not abandon its constructor or
        # release its lock to a second open while the first worker still runs.
        from clio_agent.gact.off_loop import join_cleanup  # noqa: PLC0415

        await join_cleanup(ensure_session_host(app, sid))
    else:
        await ensure_session_host(app, sid)

    def invoke() -> Any:
        token = gact_context.set_session_id(sid)
        try:
            with (
                _gact_app_context(app),
                _tool_session_context(sid, residency=True),
                # Never inside an open turn.
                view_call_transcript.collecting(
                    app,
                    sid,
                    always_record=page,
                    origin=view_call_transcript.PAGE_CALL_ORIGIN
                    if page
                    else view_call_transcript.VIEW_CALL_ORIGIN,
                ),
                call_origin.scope("view"),  # the server sees the view's call (FP-D7)
            ):
                return operation(_bound_executor(app, sid, record))
        finally:
            gact_context.reset(token)

    return await view_call_cancel.run(app, invoke, request=request)


def _resolve_app_tool(executor: Any, record: MCPAppRecord, requested: str) -> str:
    """Resolve an app call without allowing cross-namespace tool access."""

    definitions = executor.get_all_tool_definitions()
    namespace = record.source_namespace
    if not namespace:
        raise PermissionError("MCP App has no exact originating server namespace; tool call denied")
    full_name = requested
    if not requested.startswith(f"{namespace}_"):
        full_name = f"{namespace}_{requested}"
    if not full_name.startswith(f"{namespace}_"):
        raise PermissionError("MCP App cannot call a different server namespace")
    tool = definitions.get(full_name)
    if tool is None or not _tool_visible_to_app(tool):
        raise PermissionError(f"tool {requested!r} is not exposed to this MCP App")
    return full_name


def register_mcp_app_routes(app: FastAPI, deps: GactDeps) -> None:
    """Register MCP App routes while preserving the public integration seam."""

    from clio_agent.gact.mcp_app_routes import (  # noqa: PLC0415
        register_mcp_app_routes as register_routes,
    )
    from clio_agent.gact.view_pending import register_view_pending_routes  # noqa: PLC0415

    register_view_pending_routes(app)  # first: ``pending/{pid}`` before ``{app_id}/…``
    register_routes(app, deps)
    from clio_agent.gact.mcp_app_calls import register_mcp_app_reopen_routes  # noqa: PLC0415

    register_mcp_app_reopen_routes(app)


from clio_agent.gact.mcp_app_cleanup import (  # noqa: E402 - owner module, re-exported
    _schedule_rejected_cleanup,
    cleanup_all_mcp_apps,
    cleanup_session_mcp_apps,
)

__all__ = [
    "DISPLAY_MODES",
    "MCP_APP_MIME_TYPE",
    "MCPAppAdmissionError",
    "MCPAppRegistry",
    "call_tool_result_to_observer",
    "call_tool_result_to_wire",
    "cleanup_all_mcp_apps",
    "cleanup_session_mcp_apps",
    "install_mcp_app_runtime",
    "read_resource_result_to_wire",
    "recorded_mcp_app_observer_skips",
    "register_mcp_app_routes",
    "registry_limit",
    "registry_ttl_s",
    "_SANDBOX_DOCUMENT",
    "_csp_header",
    "_host_origin",
    "_request_origin",
    "_safe_sources",
    "_sandbox_url",
]
