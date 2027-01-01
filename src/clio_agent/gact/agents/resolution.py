"""Which agent a session runs: its pinned plugin resolution.

A session freezes its resolved plugin set at start (``plugins-and-composition.md``,
"Sessions are pinned"). Session metadata carries:

* ``agent_ref`` -- the agent (``clio/standard``, ``user/my-default``, ...);
* ``agent_delta`` -- plugins added or removed inside this live session;
* ``agent_resolution`` -- the digest of the pinned :class:`Resolution`.

Parent updates reach the next session. A newly installed version of a plugin the
session holds moves an open session onto it once it resolves
(:mod:`clio_agent.gact.plugin_update_follow`); a session not open moves when opened.
Adding or removing a plugin inside a live session reruns stage 2 and pins the
new result (:func:`pin_session_agent`). A defined subagent's child session pins
its own resolution, computed from the parent's. A pin's MCP servers start from each
plugin's installed copy, never an older one (:mod:`clio_agent.plugins.installed_servers`).

Every function here is a query or an explicit pin; nothing falls back silently.
A session whose agent cannot resolve fails with the typed resolution errors.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.gact.types import AgentDef
from clio_agent.gact.unattended import UNATTENDED_KEY, run_root
from clio_agent.gact.workflow_state.schema import (
    GENERIC_WORKFLOW_STATE_SCHEMA,
    WorkflowStateSchema,
)
from clio_agent.plugins.modes import ConversationMode, normalize_conversation_mode
from clio_agent.plugins.resolve import (
    Delta,
    Resolution,
    ResolutionError,
    delegable_subagents,
    peer_targets,
)
from clio_agent.plugins.service import DEFAULT_AGENT, PluginService

if TYPE_CHECKING:
    from fastapi import FastAPI

AGENT_REF_KEY = "agent_ref"
AGENT_DELTA_KEY = "agent_delta"
AGENT_RESOLUTION_KEY = "agent_resolution"
SUBAGENT_KEY = "agent_subagent"
#: Session metadata the server sets on a session a script starts, attended or not.
FROM_SCRIPT_KEY = "from_script"


class SessionAgentUnavailable(RuntimeError):
    """The session's agent cannot be resolved; ``errors`` are the typed reasons."""

    def __init__(self, ref: str, reason: str, errors: list[dict[str, Any]]) -> None:
        detail = "; ".join(str(row.get("message") or row) for row in errors) or reason
        super().__init__(f"agent {ref!r} cannot run: {detail}")
        self.ref = ref
        self.reason = reason
        self.errors = errors


def plugin_service(app: Any) -> PluginService:
    """The app's plugin service (installed by ``build_app``)."""

    service = getattr(getattr(app, "state", None), "plugin_service", None)
    if service is None:
        raise RuntimeError("plugin service is not installed on this app")
    return service


def _session_metadata(app: Any, session_id: str) -> Mapping[str, Any]:
    sess = app.state.sessions.get(session_id) if session_id else None
    metadata = getattr(sess, "metadata", None) if sess is not None else None
    return metadata if isinstance(metadata, Mapping) else {}


def session_delta(app: Any, session_id: str) -> Delta:
    raw = _session_metadata(app, session_id).get(AGENT_DELTA_KEY) or {}
    if not isinstance(raw, Mapping):
        return Delta()
    return Delta(
        tuple(str(v) for v in raw.get("add") or ()), tuple(str(v) for v in raw.get("remove") or ())
    )


def default_agent_ref(app: Any) -> str:
    store = getattr(getattr(app, "state", None), "session_defaults", None)
    defaults = store.get() if store is not None and hasattr(store, "get") else store
    value = getattr(defaults, "agent_ref", "") if defaults is not None else ""
    return str(value or DEFAULT_AGENT)


def default_conversation_mode(app: Any) -> ConversationMode:
    store = getattr(getattr(app, "state", None), "session_defaults", None)
    defaults = store.get() if store is not None and hasattr(store, "get") else store
    value = getattr(defaults, "conversation_mode", None) if defaults is not None else None
    return normalize_conversation_mode(value)


def session_conversation_mode(app: Any, session_id: str) -> ConversationMode:
    sess = app.state.sessions.get(session_id) if session_id else None
    if sess is None:
        return default_conversation_mode(app)
    return normalize_conversation_mode(getattr(sess, "conversation_mode", None))


def takes_plugin_files(app: Any, session_id: str) -> bool:
    """Whether the plugin files of the person and the project apply to a conversation.

    A script's run has what its class names and no more.
    """

    root = run_root(app, session_id)
    metadata = getattr(root, "metadata", None) or {}
    return not (metadata.get(FROM_SCRIPT_KEY) or metadata.get(UNATTENDED_KEY))


def resolve_for_session(
    app: Any,
    ref: str,
    delta: Delta | None = None,
    *,
    mode: str | None = None,
    session_id: str = "",
    new: Iterable[str] | None = None,
    workspace_id: str = "",
    mine: bool = True,
) -> Resolution:
    """Resolve an agent for a session without touching any session.

    With ``session_id`` the connectors a script brought to that session are on, and the plugin
    files of its project apply, and those its conversation was given. For a session that is not there yet, ``workspace_id`` names the
    project, and ``mine`` is off when a script starts it. ``new`` are the additions of
    ``delta`` named for the first time (by default all of them).
    """

    from clio_agent.gact import plugin_scope  # noqa: PLC0415 - import cycle
    from clio_agent.gact.project_plugins import (  # noqa: PLC0415
        session_plugins,
        session_project,
        workspace_project,
    )
    from clio_agent.gact.session_inputs import connectors_on  # noqa: PLC0415
    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

    delta = delta or Delta()
    given: tuple[str, ...] = ()
    if session_id:
        project, mine = session_project(app, session_id), takes_plugin_files(app, session_id)
        if mine:
            given = plugin_scope.used(app, session_id, session_plugins(app, session_id))
            # One the conversation has had joins as those that apply everywhere do: a version
            # of it that does not fit is left out, and the conversation goes on.
            had = {it for it in given if new is not None and it not in set(new)}
            delta = Delta(tuple(it for it in delta.add if it not in had), delta.remove)
            given = tuple(it for it in given if it not in delta.add)
    else:
        project = workspace_project(app, workspace_id)
    try:
        with connectors_on(app, session_id):
            return plugin_service(app).resolve(
                ref, delta=delta, mode=mode, new=new, mine=mine, project=project, given=given
            )
    except AgentNotFound as exc:
        raise SessionAgentUnavailable(
            ref, exc.reason, [{"code": exc.reason, "message": str(exc)}]
        ) from exc
    except ResolutionError as exc:
        raise SessionAgentUnavailable(
            ref, "agent_resolution_failed", [row.to_dict() for row in exc.diagnostics]
        ) from exc


def resolution_metadata(resolution: Resolution, *, ref: str, delta: Delta) -> dict[str, Any]:
    """The session metadata patch that pins ``resolution``."""

    from clio_agent.plugins import person_peers  # noqa: PLC0415

    delta = person_peers.with_marketplace(delta, resolution)
    return {
        AGENT_REF_KEY: ref,
        AGENT_DELTA_KEY: delta.to_dict(),
        AGENT_RESOLUTION_KEY: resolution.digest,
    }


def prepare_session_agent(
    app: Any,
    metadata: dict[str, Any],
    ref: str = "",
    *,
    conversation_mode: str | None = None,
    workspace_id: str = "",
) -> Resolution:
    """Resolve a new session's agent and add its pin to ``metadata`` (in place).

    ``workspace_id`` is the session's: the plugin files of its project apply. Without it they
    join with the session's first message. ``ref`` (or ``metadata["agent_ref"]``) names the agent; the session
    defaults' agent, else ``clio/standard``, otherwise. A session whose agent
    does not resolve is refused with the typed resolution errors.
    """

    chosen = ref or str(metadata.get(AGENT_REF_KEY) or "") or default_agent_ref(app)
    chosen_mode = (
        normalize_conversation_mode(conversation_mode)
        if conversation_mode is not None
        else default_conversation_mode(app)
    )
    delta = Delta()
    raw = metadata.get(AGENT_DELTA_KEY)
    if isinstance(raw, Mapping):
        delta = Delta(
            tuple(str(v) for v in raw.get("add") or ()),
            tuple(str(v) for v in raw.get("remove") or ()),
        )
    resolution = resolve_for_session(
        app,
        chosen,
        delta,
        mode=chosen_mode,
        workspace_id=workspace_id,
        mine=not (metadata.get(FROM_SCRIPT_KEY) or metadata.get(UNATTENDED_KEY)),
    )
    metadata.update(resolution_metadata(resolution, ref=chosen, delta=delta))
    return resolution


class PinReplaced(RuntimeError):
    """Someone else pinned the conversation between reading its pin and replacing it."""


def pin_session_agent(
    app: Any,
    session_id: str,
    *,
    ref: str | None = None,
    delta: Delta | None = None,
    conversation_mode: str | None = None,
    basis: Callable[[Resolution], dict[str, Any]] | None = None,
    replaces: str | None = None,
) -> Resolution:
    """Rerun stage 2 for a session and pin the result to it.

    ``basis`` gives, for the new resolution, what becomes of the prompt basis
    (:mod:`~clio_agent.gact.agents.prompt_basis`), written together with the pin.
    With ``replaces``, the digest of the pin that was read, a pin made meanwhile stays.

    Raises:
        PinReplaced: The conversation is no longer pinned to ``replaces``.
    """

    metadata = _session_metadata(app, session_id)
    if metadata.get(SUBAGENT_KEY):
        raise SessionAgentUnavailable(
            str(metadata.get(AGENT_REF_KEY) or ""),
            "subagent_plugins_fixed",
            [
                {
                    "code": "subagent_plugins_fixed",
                    "message": "a defined subagent's plugins come from its definition",
                }
            ],
        )
    chosen = ref or str(metadata.get(AGENT_REF_KEY) or "") or default_agent_ref(app)
    applied = delta if delta is not None else session_delta(app, session_id)
    chosen_mode = (
        normalize_conversation_mode(conversation_mode)
        if conversation_mode is not None
        else session_conversation_mode(app, session_id)
    )
    had = session_delta(app, session_id).add
    resolution = resolve_for_session(
        app,
        chosen,
        applied,
        mode=chosen_mode,
        session_id=session_id,
        new=[added for added in applied.add if added not in had],
    )
    patch = resolution_metadata(resolution, ref=chosen, delta=applied)
    if basis is not None:
        patch |= basis(resolution)
    written = app.state.sessions.update(
        session_id,
        metadata_patch=patch,
        expected_metadata=None if replaces is None else {AGENT_RESOLUTION_KEY: replaces},
        agent={"id": resolution.agent["id"]},
        conversation_mode=chosen_mode,
    )
    if replaces is not None and written is None:
        raise PinReplaced(session_id)
    # A new or switched agent whose plugins need what is not ready asks once (LZ-D2).
    from clio_agent.gact.agent_needs import ensure_card_safely  # noqa: PLC0415

    ensure_card_safely(app, session_id, resolution)
    return resolution


def apply_session_conversation_mode(
    app: Any, session_id: str, conversation_mode: str
) -> Resolution:
    """Switch a live session's conversation mode and apply its plugin layer from the next step."""

    from clio_agent.gact import plugin_tabs, session_warmup  # noqa: PLC0415
    from clio_agent.gact.agents import prompt_basis  # noqa: PLC0415
    from clio_agent.gact.plugin_update_follow import announce  # noqa: PLC0415

    previous = str(_session_metadata(app, session_id).get(AGENT_RESOLUTION_KEY) or "")
    resolution = pin_session_agent(app, session_id, conversation_mode=conversation_mode)
    prompt_basis.settle_basis(app, session_id)
    session_warmup.start_session_warmup(app, session_id, trigger="mode_changed")
    plugin_tabs.session_agent_changed(app, session_id)
    announce(app, session_id, previous, resolution)
    return resolution


def pinned_resolution(app: Any, digest: str, ref: str = "") -> Resolution:
    """The stored resolution with ``digest`` (cached per app)."""

    cache = per_app_dict("pinned_resolutions", app=app)
    cached = cache.get(digest)
    if cached is not None:
        return cached
    pinned = plugin_service(app).pinned(digest)
    if pinned is None:
        raise SessionAgentUnavailable(
            ref,
            "agent_resolution_missing",
            [
                {
                    "code": "agent_resolution_missing",
                    "message": f"pinned resolution {digest} is not stored",
                }
            ],
        )
    cache[digest] = pinned
    return pinned


def _upgrade_bootstrap_session(app: Any, session_id: str, previous: str) -> Resolution:
    """Promote a session pinned to the temporary bootstrap agent to full ``clio/standard``."""
    from clio_agent.gact import plugin_tabs, session_warmup  # noqa: PLC0415
    from clio_agent.gact.agents import prompt_basis  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415

    resolution = pin_session_agent(app, session_id)
    prompt_basis.settle_basis(app, session_id, promote_loaded=False)
    session_warmup.start_session_warmup(app, session_id, trigger="marketplace_synced")
    plugin_tabs.session_agent_changed(app, session_id)
    trace.event(
        "PLUGINS",
        "bootstrap_standard_upgraded session=%s from=%s to=%s skills=%d",
        session_id,
        previous,
        resolution.digest,
        len(resolution.skills),
    )
    return resolution


def promote_stand_in(app: Any, session_id: str, pinned: Resolution) -> Resolution | None:
    """Move a conversation off the built-in stand-in for ``clio/standard``, if it is on it.

    A turn runs on one pin throughout, so a conversation on a turn stays on the stand-in
    until the turn ends (:func:`~clio_agent.gact.plugin_update_follow.follow_before_turn`).

    Returns:
        The full agent's resolution, or ``None`` when ``pinned`` is not the stand-in, a turn
        is running, or the marketplace's agent is not ready to take its place: the
        marketplace sync promotes the conversation as it ends, and its first message waits
        for that.
    """

    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    svc = plugin_service(app)
    if not svc.is_bootstrap_standard(pinned) or not svc.has_installed_default_agent():
        return None
    if turn_running(app, session_id):
        return None
    return _upgrade_bootstrap_session(app, session_id, pinned.digest)


def upgrade_bootstrap_sessions(app: Any) -> list[str]:
    """Promote every session pinned to the bootstrap fallback once the marketplace lands.

    One on a turn is promoted when its turn ends.
    """
    from clio_agent.runtime import trace  # noqa: PLC0415

    svc = plugin_service(app)
    if not svc.has_installed_default_agent():
        return []
    sessions_store = getattr(app.state, "sessions", None)
    if sessions_store is None:
        return []
    upgraded: list[str] = []
    for sid in sessions_store.ids():
        if not sid:
            continue
        metadata = _session_metadata(app, sid)
        digest = str(metadata.get(AGENT_RESOLUTION_KEY) or "")
        if not digest or metadata.get(SUBAGENT_KEY):
            continue
        try:
            current = pinned_resolution(app, digest, str(metadata.get(AGENT_REF_KEY) or ""))
        except SessionAgentUnavailable:
            continue
        if promote_stand_in(app, sid, current) is not None:
            upgraded.append(sid)
        elif svc.is_bootstrap_standard(current):
            trace.event("PLUGINS", "bootstrap_standard_upgrade_deferred_busy session=%s", sid)
    return upgraded


def session_resolution(app: Any, session_id: str) -> Resolution:
    """The resolution pinned to ``session_id``; pins one at first use."""

    metadata = _session_metadata(app, session_id)
    digest = str(metadata.get(AGENT_RESOLUTION_KEY) or "")
    if not digest:
        return pin_session_agent(app, session_id)
    ref = str(metadata.get(AGENT_REF_KEY) or "")
    resolution = pinned_resolution(app, digest, ref)
    if metadata.get(SUBAGENT_KEY):
        return resolution
    if (promoted := promote_stand_in(app, session_id, resolution)) is not None:
        return promoted
    svc = plugin_service(app)
    from clio_agent.connectors.follow import drifted  # noqa: PLC0415
    from clio_agent.gact.session_inputs import connectors_on  # noqa: PLC0415

    with connectors_on(app, session_id):
        moved = drifted(resolution)
    if moved:
        # A connector whose plugin this conversation has was turned off, or on again.
        from clio_agent.gact.connector_follow import follow_connectors  # noqa: PLC0415

        return follow_connectors(app, session_id)
    from clio_agent.gact.plugin_update_follow import follow_session  # noqa: PLC0415
    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    if not turn_running(app, session_id) and follow_session(
        app, session_id, agent_specs=svc.store.agent_specs()
    ):
        updated_digest = str(_session_metadata(app, session_id).get(AGENT_RESOLUTION_KEY) or "")
        if updated_digest and updated_digest != digest:
            return pinned_resolution(app, updated_digest, ref)
    return resolution


def resolution_agent_def(resolution: Resolution) -> AgentDef:
    """The executable ``AgentDef`` of a resolved agent or subagent."""

    agent = resolution.agent
    metadata = {
        "definition_kind": "plugin_agent",
        "agent_ref": agent.get("ref", ""),
        "agent_kind": agent.get("kind", "agent"),
        "resolution_digest": resolution.digest,
        "flow": dict(agent.get("flow") or {"id": "react", "options": {}}),
        "plugins": [row["id"] for row in resolution.plugins],
        "mcp_namespaces": sorted(resolution.mcp_servers),
        "prefers": dict(resolution.model.get("prefers") or {}),
        "skill_files": sorted({(row["plugin"], str(row["path"])) for row in resolution.skills}),
    }
    structured = dict(agent.get("structured_outputs") or {})
    if resolution.workflow_state is not None:
        # A plugin declaring a workflow_state vocabulary makes its agents emit it.
        structured.setdefault("workflow_state", True)
    parameters: dict[str, Any] = {}
    if int(agent.get("max_iters") or 0) > 0:
        parameters["max_iters"] = int(agent["max_iters"])
    return AgentDef(
        id=str(agent["id"]),
        source="plugin",
        title=str(agent.get("name") or agent["id"]),
        description=str(agent.get("description") or ""),
        parent_id=str(agent.get("parent") or "") if agent.get("kind") == "subagent" else "",
        system_prompt=resolution.prompt_text,
        module={"kind": "react"},
        structured_outputs=structured,
        tools=[row["name"] for row in resolution.tools],
        skills=[row["id"] for row in resolution.skills],
        # An agent may invoke exactly the commands its plugins ship.
        parameters=parameters,
        metadata=metadata,
        tier=2 if agent.get("kind") == "subagent" else 1,
    )


def session_agent_def(app: Any, session_id: str) -> AgentDef:
    """The session's agent, with the zero-tool allowlist applied.

    A memory tool this session may not have (memory off, a delegated child's writes)
    is withheld at build time; its prompt fragment leaves with it (memory ledger MD8).
    """

    from clio_agent.plugins.compose_final import final_prompt_text  # noqa: PLC0415

    resolution = session_resolution(app, session_id)
    agent_def = withhold_session_tools(app, session_id, resolution_agent_def(resolution))
    withheld = session_withheld_tools(app, session_id, resolution.tool_names)
    prompt = final_prompt_text(
        agent_def.system_prompt,
        resolution.prompt,
        [name for name in resolution.tool_names if name not in withheld],
        delegated=session_is_delegated(app, session_id),
        provider=session_provider_id(app, session_id),
        model=session_model_id(app, session_id),
    )
    agent_def = agent_def.model_copy(update={"system_prompt": prompt})
    return apply_session_tool_allowlist(app, agent_def, session_id=session_id)


def _session_model_field(session: Any, key: str) -> str:
    raw = getattr(session, "model", None)
    if isinstance(raw, Mapping):
        return str(raw.get(key) or "")
    return str(getattr(raw, key, "") or "")


def session_provider_id(app: Any, session_id: str) -> str:
    """The provider id the session's model runs on: the session's own choice, else the
    service's default provider (what an unset choice runs on)."""
    session = app.state.sessions.get(session_id)
    chosen = _session_model_field(session, "provider_id")
    if chosen:
        return chosen
    config = getattr(getattr(app.state, "agent", None), "_provider_config", None)
    return str(getattr(config, "provider", "") or "")


def session_model_id(app: Any, session_id: str) -> str:
    """The model id the session runs: the session's own choice, else the service's
    default model (what an unset choice runs)."""
    session = app.state.sessions.get(session_id)
    chosen = _session_model_field(session, "model_id")
    if chosen:
        return chosen
    config = getattr(getattr(app.state, "agent", None), "_provider_config", None)
    return str(getattr(config, "model", "") or "")


def session_withheld_tools(app: Any, session_id: str, names: Iterable[str]) -> dict[str, str]:
    """``{tool: typed reason}`` for the memory tools of ``names`` this session may not have."""
    session = app.state.sessions.get(session_id)
    if session is None:
        return {}
    from clio_agent.gact.memory.policy import session_policy  # noqa: PLC0415

    policy = session_policy(app, session)
    out = {name: policy.withheld(name) for name in names}
    return {name: reason for name, reason in out.items() if reason}


def session_is_delegated(app: Any, session_id: str) -> bool:
    """Whether another agent started this session (FD10): spawned work, a flow member
    or a workflow step. Conversations, branches and side sessions are root sessions,
    because a person reads them."""
    from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    return session is not None and session_kind(session) == "agent"


def withhold_session_tools(app: Any, session_id: str, agent_def: AgentDef) -> AgentDef:
    """``agent_def`` without the memory tools this session may not have (memory ledger
    MD8). Their prompt fragments go when the builder composes the prompt for the final
    tools (:mod:`clio_agent.gact.agents.agent_prompt`), as do the fragments scoped to the
    other kind of session (``when.session``).
    """
    withheld = set(session_withheld_tools(app, session_id, agent_def.tools))
    if not withheld:
        return agent_def
    tools = [name for name in agent_def.tools if name not in withheld]
    return agent_def.model_copy(update={"tools": tools})


def resolve_session_agent(app: Any, agent_id: str, *, session_id: str) -> AgentDef | None:
    """The session's agent, or one of its defined subagents, by id (None if neither)."""

    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable:
        return None
    if not agent_id or agent_id in (resolution.agent.get("id"), resolution.agent.get("ref")):
        return session_agent_def(app, session_id)
    if not any(row["id"] == agent_id for row in resolution.subagents):
        return None
    return resolution_agent_def(resolve_session_subagent(app, session_id, resolution, agent_id))


def resolve_session_subagent(
    app: Any, session_id: str, parent: Resolution, agent_id: str
) -> Resolution:
    """``parent``'s subagent ``agent_id``, with the connectors that are on in the session."""

    from clio_agent.gact.session_inputs import connectors_on  # noqa: PLC0415

    with connectors_on(app, session_id):
        return plugin_service(app).resolve_subagent(parent, agent_id)


def apply_session_tool_allowlist(
    app: Any, agent_def: AgentDef, *, session_id: str = ""
) -> AgentDef:
    """Force an agent to ZERO tools when its session carries an empty ``tool_allowlist``.

    The agent-driven elicitation answer child turn must have no tool surface at
    all, so a server's elicitation message cannot drive a tool-capable turn.
    ``tool_allowlist`` is stamped when the child session is minted. Only the
    explicit empty list is handled; an absent or non-empty allowlist is a no-op.
    """

    allowlist = _session_metadata(app, session_id).get("tool_allowlist")
    if not isinstance(allowlist, (list, tuple)) or allowlist:
        return agent_def
    return agent_def.model_copy(
        update={"tools": [], "skills": [], "module": {"kind": "chain_of_thought"}}
    )


def _runtime_workspace_catalog_cwd(
    app: "FastAPI",
    *,
    workspace_id: str = "",
    session_id: str = "",
) -> Path | None:
    """The bound workspace root of a session (or workspace), if any."""

    wid = workspace_id
    if session_id:
        sess = app.state.sessions.get(session_id)
        if sess is not None:
            wid = wid or str(getattr(sess, "workspace_id", "") or "")
    if not wid:
        return None
    ws = app.state.workspaces.get(wid)
    if ws is None:
        return None
    root_path = str(getattr(ws, "root_path", "") or "")
    return Path(root_path).expanduser() if root_path else None


def session_workflow_state_schema(
    app: "FastAPI | None", session_id: str = ""
) -> WorkflowStateSchema:
    """The typed ``workflow_state`` vocabulary a session's plugins declare.

    A plugin declares it under ``ai.iowarp.clio.workflow_state``. When no
    resolved plugin declares one, the generic presence-only engine runs and a
    ``workflow_state_schema_absent`` reason is recorded once per pinned
    resolution (no silent fallback).
    """

    if app is None or not session_id or getattr(app, "state", None) is None:
        return GENERIC_WORKFLOW_STATE_SCHEMA
    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable:
        return GENERIC_WORKFLOW_STATE_SCHEMA
    cache = per_app_dict("workflow_state_schemas", app=app)
    cached = cache.get(session_id)
    if cached is not None and cached[0] == resolution.digest:
        return cached[1]
    declaration = resolution.workflow_state
    if isinstance(declaration, Mapping):
        schema = WorkflowStateSchema.model_validate(declaration)
    else:
        schema = GENERIC_WORKFLOW_STATE_SCHEMA
        from clio_agent.gact.streaming import _record_workflow_schema_fallback  # noqa: PLC0415

        _record_workflow_schema_fallback(
            app,
            session_id,
            "workflow_state_schema_absent",
            f"agent {resolution.agent.get('ref')} has no plugin declaring a workflow_state schema",
        )
    cache[session_id] = (resolution.digest, schema)
    return schema


def spawn_targets(resolution: Resolution) -> list[dict[str, str]]:
    """Agents this agent may start as children: its defined subagents and its peers.

    General subagents (installed agents started with only a task prompt) are
    available through the ``delegation`` plugin and are listed by the spawn
    tool itself.
    """

    return [
        {"id": row["id"], "plugin": row["plugin"], "description": row["description"]}
        for row in [*delegable_subagents(resolution), *peer_targets(resolution)]
    ]


def supplied_server_values(
    app: Any, mcp_servers: Mapping[str, Mapping[str, Any]], *, workspace_root: Path | None
) -> dict[str, str]:
    """The CLIO-supplied values a resolution's MCP servers reference.

    ``${CLIO_PROVENANCE_CONFIG}`` writes the provenance handoff for the
    session's workspace. An incomplete handoff is traced, not hidden; the
    server reads the problems from the file it was given.
    ``${CLIO_SOURCE_RANGE_ORIGIN}`` is the loopback prefix of the byte-range route.
    ``${CLIO_SAVED_SSH_CONFIG}`` is the OpenSSH config file of this CLIO's saved SSH
    hosts; without an infrastructure store it is not supplied, so its ``:-`` default
    applies.
    """

    from clio_agent.plugins.servers import (  # noqa: PLC0415
        PROVENANCE_CONFIG_VAR,
        RANGE_ORIGIN_VAR,
        SAVED_SSH_CONFIG_VAR,
        THEME_FILE_VAR,
        references_variable,
    )

    specs = {name: row.get("spec") for name, row in mcp_servers.items()}
    values: dict[str, str] = {}
    if references_variable(specs, THEME_FILE_VAR):
        from clio_agent.runtime.theme_tokens import ensure_theme_file  # noqa: PLC0415

        values[THEME_FILE_VAR] = str(ensure_theme_file())
    if references_variable(specs, RANGE_ORIGIN_VAR):
        from clio_agent.gact.storage.range_handles import range_origin  # noqa: PLC0415

        values[RANGE_ORIGIN_VAR] = range_origin(app)
    if references_variable(specs, SAVED_SSH_CONFIG_VAR):
        store = getattr(getattr(app, "state", None), "infrastructure_store", None)
        path = store.saved_ssh_config_path() if store is not None else None
        if path is not None:
            values[SAVED_SSH_CONFIG_VAR] = str(path)
    if not references_variable(specs, PROVENANCE_CONFIG_VAR):
        return values
    from clio_agent.gact.provenance.handoff import write_provenance_handoff  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415

    path, handoff = write_provenance_handoff(app, workspace_root=workspace_root)
    if handoff.problems:
        trace.event(
            "PLUGIN-SERVERS",
            "provenance_handoff_incomplete path=%s problems=%s",
            path,
            ",".join(problem.code for problem in handoff.problems),
        )
    values[PROVENANCE_CONFIG_VAR] = str(path)
    return values


def session_server_set(app: Any, session_id: str) -> str:
    """The plugin MCP server set of a session's agent ("" when it has none).

    An unresolvable agent mounts no plugin servers; its turn fails with the
    typed resolution errors on its own path.
    """

    from clio_agent.plugins.servers import (  # noqa: PLC0415
        ConnectionUnavailable,
        register_server_set,
    )

    if app is None or not session_id:
        return ""
    from clio_agent.gact.agents.prompt_basis import mounted_servers  # noqa: PLC0415

    try:
        servers = mounted_servers(app, session_id, session_resolution(app, session_id))
    except SessionAgentUnavailable:
        return ""
    from clio_agent.gact.session_inputs import server_token, without_lost  # noqa: PLC0415
    from clio_agent.plugins.installed_servers import follow_installed  # noqa: PLC0415

    servers = without_lost(app, session_id, servers)
    store = plugin_service(app).store
    servers = follow_installed(servers, store.every_installed_record(), store.trusted)
    if not servers:
        return ""
    supplied = supplied_server_values(
        app, servers, workspace_root=_runtime_workspace_catalog_cwd(app, session_id=session_id)
    )
    from clio_agent.gact.connector_values import session_overlay  # noqa: PLC0415

    try:
        return register_server_set(
            servers,
            supplied,
            connections=_session_connections(app, session_id),
            connector_values=session_overlay(app, session_id),
            run_token=server_token(app, session_id),
        )
    except ConnectionUnavailable as exc:
        raise SessionAgentUnavailable(
            "",
            "mcp_connection_unavailable",
            [{"code": "mcp_connection_unavailable", "message": str(exc)}],
        ) from exc


def _session_connections(app: Any, session_id: str) -> dict[str, Any]:
    """The saved MCP connections, and that of each connector a script brought the inputs of,
    which is saved only once the person turns it on."""

    from clio_agent.connectors import materialize, state  # noqa: PLC0415
    from clio_agent.gact.mcp_user_configuration import list_user_mcp_servers  # noqa: PLC0415
    from clio_agent.gact.session_inputs import given_secrets  # noqa: PLC0415

    saved = dict(list_user_mcp_servers())
    if given := given_secrets(app, session_id):
        entries = state.all_entries()
        for connector_id in given.keys() & entries.keys():
            if (saved.get(connector_id) or {}).get(materialize.CONNECTOR_KEY) != connector_id:
                saved[connector_id] = materialize.declaration(entries[connector_id])
    return saved


def agent_server_set(app: Any, ref: str) -> str:
    """The plugin MCP server set an agent would mount (draft warm-up, no session)."""

    from clio_agent.plugins.servers import (  # noqa: PLC0415
        ConnectionUnavailable,
        register_server_set,
    )

    try:
        resolution = plugin_service(app).resolve(
            ref, mode=default_conversation_mode(app), pin=False
        )
    except Exception:  # noqa: BLE001 - warm-up is best effort; the turn reports typed errors
        return ""
    supplied = supplied_server_values(app, resolution.mcp_servers, workspace_root=None)
    from clio_agent.gact.mcp_user_configuration import list_user_mcp_servers  # noqa: PLC0415

    try:
        return register_server_set(
            resolution.mcp_servers, supplied, connections=list_user_mcp_servers()
        )
    except ConnectionUnavailable as exc:
        raise SessionAgentUnavailable(
            ref,
            "mcp_connection_unavailable",
            [{"code": "mcp_connection_unavailable", "message": str(exc)}],
        ) from exc
