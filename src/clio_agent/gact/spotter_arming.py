"""Arm-time executability validation for the ``spotter-ai`` standing watcher.

Owner module for the question :func:`clio_agent.gact.spotter_watcher.sync_watcher_for_mode`
must answer BEFORE it arms: *can the watcher this session is about to depend on
actually execute?*

The live defect this closes (qualification sessions ``sess_71d5473bda17`` /
``sess_a35cd5416d46``): the ``spotter-ai`` agent's plugin declares its MCP
server as ``uv run --project ${SPOTTER_IMPL_DIR} ... --clio-config
${SPOTTER_CLIO_CONFIG}``. With those deployment variables unset the declaration
never resolves, so the watcher child mounts ZERO ``spotter_*`` tools and errors
``custom_agent_tools_unavailable`` on every wake — while arming itself reported
success and the agent still listed as installed and valid. The fail-closed clearance barrier
(:mod:`clio_agent.gact.spotter_clearance`) then auto-denied EVERY destructive
tool call with ``spotter_watcher_check_failed``: an armed session was a total
write lockout whose first operator signal was a denial storm instead of an
arm-time diagnosis.

The SECOND live defect this closes (``sess_086cf23a960b``): checking the
launcher's ``--project`` DIRECTORY is not the same as checking that its ENTRY
POINT can spawn. ``SPOTTER_IMPL_DIR`` was set and the directory existed, but the
impl venv had been created and never synced (a bare ``python.exe``, no
``site-packages``); the gate passed, ``uv run --project <dir> --no-sync
spotter-mcp`` died "program not found", and the watcher errored
``custom_agent_tools_unavailable`` on every wake — the same denial storm, one
layer deeper. So a recognized ``uv run`` launcher now also has its console
script resolved against the project's virtual environment.

**Static, never a probe.** Nothing is launched here: no subprocess is spawned,
no handshake runs, no tool is listed. The watcher agent's plugin servers
are normalized through the SAME parser the runtime mounts them with
(:func:`clio_agent.tools.mcp_config.spec_from_declaration`, which performs the
``${VAR}`` / ``${VAR:-default}`` expansion); a resolved stdio launcher's
``--project`` / ``--directory`` argument is stat'd, and — for the ``uv run``
shape :mod:`clio_agent.tools.uv_launcher` recognizes — so is the entry point
that argument's ``.venv`` must provide. That is the whole check —
deterministic, sub-millisecond, and it fails for exactly the deployment reason
the operator must fix.

**The entry-point half never guesses.** It applies only where its answer is
binding, and records a typed skip (never a silent pass) everywhere else:

* a launcher that is not the modeled ``uv run <console-script>`` shape — a
  ``node`` / ``npx`` / ``python -m`` server, or a ``uv`` argv carrying a flag
  the parser does not model — keeps the directory-only behavior, because
  mistaking a flag's value for an entry point would manufacture a FALSE
  refusal of a working deployment;
* a ``uv run`` WITHOUT ``--no-sync`` provisions its own environment before
  exec, so an absent or half-populated venv is not a static precondition
  failure and is not refused;
* a launcher that redirects the environment via ``UV_PROJECT_ENVIRONMENT``
  does not use ``<project>/.venv``, so there is nothing this module can stat.

**Fail closed AT ARMING.** A refusal REFUSES THE TRANSITION into ``spotter-ai``
with a typed HTTP 422 (:data:`SPOTTER_ARMING_REASONS`) carrying the stable
reason plus the unresolvable spec detail (which environment variable, which
path), rather than arming a watcher that cannot run. Because the route seam is
reached after the session store has already persisted the transition (the two
call sites in ``gact/routes/sessions.py`` are ``create``-then-sync and
``update``-then-sync), the refusal also UNDOES that persisted transition before
raising, so the caller's 422 never leaves a half-armed session behind:

* a refused CREATE deletes the just-minted session row — the caller never
  received its id, and nothing must be able to open a locked-out session later
  (the store's ``session.created`` / ``session.deleted`` lifecycle pair is
  emitted honestly; the refusal's own trace line names the rollback);
* a refused PATCH restores ``approval_mode`` to the session's prior value
  BEFORE the route publishes its ``session.updated`` event, so no subscriber
  ever observes the refused mode. Other fields in the same PATCH body stay
  applied — only the mode transition is refused, and the 422 says so.

An absent or unresolvable watcher agent is refused with the unmountable reason.
An installed watcher that declares no servers needs no server-path resolution.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Optional

from clio_agent.runtime import trace
from clio_agent.tools.uv_launcher import (
    VENV_STATE_ENTRYPOINT_ABSENT,
    VENV_STATE_MISSING,
    VENV_STATE_UNSYNCED,
    entrypoint_venv_state,
    parse_uv_run_launcher,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import Session
    from clio_agent.tools.mcp_config import MCPServerSpec

logger = logging.getLogger(__name__)

#: A declared MCP server for the watcher agent does not RESOLVE: an
#: environment variable its declaration references is unset, or the declaration
#: itself is invalid. The watcher would mount none of that server's tools.
REFUSAL_WATCHER_UNMOUNTABLE = "spotter_watcher_unmountable"

#: The declaration resolves, but the stdio launcher's ``--project`` /
#: ``--directory`` argument names a directory that does not exist, so the
#: subprocess dies on chdir/ENOENT (the same precondition
#: :class:`clio_agent.tools.mcp_config.MCPSpawnError` catches at mount time).
REFUSAL_WATCHER_PROJECT_MISSING = "spotter_watcher_project_missing"

#: The declaration resolves and the project directory exists, but that project's
#: virtual environment cannot provide the launcher's ENTRY POINT, so ``uv run
#: --no-sync <entrypoint>`` exits "program not found" before any MCP handshake
#: (live defect ``sess_086cf23a960b``). Carries a ``venv_state`` naming which of
#: the three distinct operator fixes applies.
REFUSAL_WATCHER_ENTRYPOINT_MISSING = "spotter_watcher_entrypoint_missing"

#: The declaration hands the server clio's provenance config
#: (``${CLIO_PROVENANCE_CONFIG}``), but that config cannot describe a query
#: store the server could open (provenance disabled, Flowcept selected without
#: its settings file, ...), so the server would exit on its config at start.
REFUSAL_WATCHER_PROVENANCE_UNAVAILABLE = "spotter_watcher_provenance_unavailable"

#: The watcher's chosen model (``metadata.spotter_model`` or the server's
#: ``fleet.spotter`` default) is not one the fleet can run it on: unknown,
#: unavailable now, or short of the watcher agent's requirements.
REFUSAL_WATCHER_MODEL_REFUSED = "spotter_watcher_model_refused"

#: Closed set of typed arm-time refusals -> the operator-facing explanation.
#: Every refusal :func:`validate_watcher_arming` returns is a key here, so a
#: caller can neither invent a reason nor lose the distinction between them.
SPOTTER_ARMING_REASONS: dict[str, str] = {
    REFUSAL_WATCHER_UNMOUNTABLE: (
        "SPOTTER surveillance was not armed: a declared MCP server for the watcher "
        "agent does not resolve, so the watcher would start with none of "
        "its tools and every protected tool call would be denied."
    ),
    REFUSAL_WATCHER_PROJECT_MISSING: (
        "SPOTTER surveillance was not armed: the watcher's declared MCP launcher "
        "points at a project directory that does not exist, so its server cannot start."
    ),
    REFUSAL_WATCHER_ENTRYPOINT_MISSING: (
        "SPOTTER surveillance was not armed: the watcher's declared MCP launcher names "
        "an entry point its project environment does not provide, so the server exits "
        "before it can offer a single tool and every protected tool call would be denied."
    ),
    REFUSAL_WATCHER_PROVENANCE_UNAVAILABLE: (
        "SPOTTER surveillance was not armed: the watcher reads clio's provenance records, "
        "and the current provenance configuration gives it no store to read."
    ),
    REFUSAL_WATCHER_MODEL_REFUSED: (
        "SPOTTER surveillance was not armed: the model chosen for the watcher is not "
        "one the connected fleet can run it on; choose one of the available models."
    ),
}

#: The typed reason emitted (never raised) when there is simply nothing to check.
_SKIP_AGENT_NOT_INSTALLED = "watcher_agent_not_installed"
_SKIP_NO_DECLARED_SERVERS = "watcher_agent_declares_no_servers"
_SKIP_RESOLUTION_FAILED = "watcher_agent_resolution_failed"

#: The typed reasons the ENTRY-POINT half declines to have an opinion (see the
#: module docstring): an unmodeled launcher shape, a launcher that provisions
#: its own environment, and one that redirects the environment elsewhere.
_SKIP_LAUNCHER_SHAPE_UNMODELED = "watcher_launcher_shape_unmodeled"
_SKIP_LAUNCHER_SYNCS_ON_START = "watcher_launcher_syncs_on_start"
_SKIP_LAUNCHER_ENVIRONMENT_REDIRECTED = "watcher_launcher_environment_redirected"

#: ``uv`` honours this variable INSTEAD of ``<project>/.venv``; when a launcher
#: sets it (or the arming environment carries it) there is no default venv to
#: stat, so the entry-point check has nothing to say.
_UV_PROJECT_ENVIRONMENT = "UV_PROJECT_ENVIRONMENT"

#: ``venv_state`` -> the operator fix that state calls for. Each is a DIFFERENT
#: action, which is why the state is reported rather than collapsed.
_VENV_STATE_DETAIL: dict[str, str] = {
    VENV_STATE_MISSING: "the project has no .venv at all",
    VENV_STATE_UNSYNCED: (
        "the project's .venv exists but was never synced (no populated site-packages)"
    ),
    VENV_STATE_ENTRYPOINT_ABSENT: (
        "the project's .venv provides no such console script and no matching distribution"
    ),
}

#: ``expand_env`` raises exactly this text for an unset required variable; the
#: variable name is the actionable half of the refusal, so it is lifted back out
#: rather than re-derived by re-scanning the declaration.
_UNSET_ENV_VAR = re.compile(
    r"required environment variable \$\{([A-Za-z_][A-Za-z0-9_]*)\} is unset"
)

#: Launcher flags whose value is a DIRECTORY that must already exist for the
#: stdio subprocess to start (``uv run --project <dir>`` / ``--directory <dir>``).
#: Only these shapes are checked — the static check never guesses at the meaning
#: of an argument it does not know.
_PROJECT_DIR_FLAGS = ("--project", "--directory")


@dataclass(frozen=True)
class WatcherArmingRefusal:
    """One typed, fully-attributed reason the watcher cannot be armed.

    Attributes:
        reason: A :data:`SPOTTER_ARMING_REASONS` key (the stable vocabulary the
            API caller and the trace both key on).
        detail: The underlying declaration-level error text.
        agent_ref: The watcher agent whose plugin server declaration failed.
        server: The declared MCP server name inside that agent's plugins.
        variable: The unset environment variable, when the failure names one.
        path: The missing directory, when the failure names one. For an
            entry-point refusal this is the launcher's project directory, which
            ``details()`` also republishes under the typed ``project_dir`` key.
        entrypoint: The console script that does not resolve, when the failure
            names one.
        venv_state: Which :mod:`clio_agent.tools.uv_launcher` state the project
            environment is in, when the failure names one — the half that tells
            the operator WHICH fix applies.
    """

    reason: str
    detail: str
    agent_ref: str
    server: str
    variable: str = ""
    path: str = ""
    entrypoint: str = ""
    venv_state: str = ""
    remedy: str = ""
    #: Further typed details (a model refusal's ``code``, ``model``, ``available``).
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def message(self) -> str:
        """The operator-facing message: the closed-set explanation + the specific fault."""

        return f"{SPOTTER_ARMING_REASONS[self.reason]} ({self.detail})"

    def details(self, session_id: str = "") -> dict[str, Any]:
        """The structured ``ErrorInfo.details`` payload for the typed 422."""

        payload: dict[str, Any] = {
            "reason": self.reason,
            "agent_ref": self.agent_ref,
            "mcp_server": self.server,
            "detail": self.detail,
        }
        if session_id:
            payload["session_id"] = session_id
        if self.variable:
            payload["environment_variable"] = self.variable
        if self.path:
            payload["path"] = self.path
        if self.entrypoint:
            payload["entrypoint"] = self.entrypoint
        if self.venv_state:
            payload["venv_state"] = self.venv_state
            payload["project_dir"] = self.path
        if self.remedy:
            payload["remedy"] = self.remedy
        return {**payload, **self.extra}


def _record_skip(reason: str, agent_ref: str, *, server: str = "", error: str = "") -> None:
    """Log + trace one typed "nothing to validate" outcome (no silent pass).

    Every availability poll reaches this, so it logs at debug and traces as a
    routing decision rather than a WARNING-level event.
    """

    logger.debug(
        "spotter_watcher_arm_check_skip reason=%s agent=%s server=%s error=%s",
        reason,
        agent_ref,
        server,
        error,
    )
    trace.route(
        "SPOTTER",
        "spotter_watcher_arm_check_skip reason=%s agent=%s server=%s error=%s",
        reason,
        agent_ref,
        server,
        error,
    )


def _declared_watcher_servers(
    app: "FastAPI", agent_ref: str, *, session_id: str = "", workspace_id: str = ""
) -> tuple[Mapping[str, Any], Mapping[str, Any], Optional[Path]]:
    """Return the watcher agent's plugin MCP servers (gateway and raw declarations).

    The watcher agent is resolved exactly as its child session will resolve it
    (``PluginService.resolve``), and its servers are expanded by the same
    ``plugins.servers`` code the gateway mounts them with, including the
    CLIO-supplied ``${CLIO_PROVENANCE_CONFIG}``.

    Returns ``(servers, raw_declarations, workspace_root)``. Both mappings are
    empty (typed-logged, never silent) when the agent declares no servers.
    Raises ``ValueError`` when the agent is not installed or does not resolve.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        _runtime_workspace_catalog_cwd,
        plugin_service,
        supplied_server_values,
    )
    from clio_agent.plugins.resolve import ResolutionError  # noqa: PLC0415
    from clio_agent.plugins.servers import server_declarations  # noqa: PLC0415
    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

    cwd = _runtime_workspace_catalog_cwd(app, workspace_id=workspace_id, session_id=session_id)
    try:
        resolution = plugin_service(app).resolve(agent_ref, pin=False)
    except AgentNotFound as exc:
        _record_skip(_SKIP_AGENT_NOT_INSTALLED, agent_ref, error=exc.reason)
        raise ValueError(f"Watcher agent is not installed: {agent_ref}") from exc
    except ResolutionError as exc:
        _record_skip(_SKIP_RESOLUTION_FAILED, agent_ref, error=str(exc))
        raise ValueError(f"Watcher agent does not resolve: {agent_ref}: {exc}") from exc
    raw = {name: dict(row["spec"]) for name, row in resolution.mcp_servers.items()}
    if not raw:
        _record_skip(_SKIP_NO_DECLARED_SERVERS, agent_ref)
        return {}, {}, cwd
    supplied = supplied_server_values(app, resolution.mcp_servers, workspace_root=cwd)
    grouped = server_declarations(resolution.mcp_servers, supplied)
    servers = {name: decl for group in grouped.values() for name, decl in group.items()}
    return servers, raw, cwd


def _unset_variable(errors: Sequence[str]) -> str:
    """Return the first unset environment variable named by a spec's errors."""

    for error in errors:
        match = _UNSET_ENV_VAR.search(error)
        if match:
            return match.group(1)
    return ""


def _project_directories(args: Sequence[str]) -> list[str]:
    """Return every ``--project`` / ``--directory`` VALUE in a launcher argv.

    Handles both spellings a declaration may use (``--project <dir>`` and
    ``--project=<dir>``). Any other argument is left alone: this check never
    guesses which arguments are paths. A flag left without a value (trailing, or
    expanded to an empty string) yields ``""`` — equally unspawnable, and
    reported as such rather than dropped.
    """

    found: list[str] = []
    expecting = False
    for raw in args:
        arg = str(raw)
        if expecting:
            found.append(arg)
            expecting = False
            continue
        for flag in _PROJECT_DIR_FLAGS:
            if arg == flag:
                expecting = True
                break
            if arg.startswith(f"{flag}="):
                found.append(arg[len(flag) + 1 :])
                break
    if expecting:
        found.append("")
    return found


def _environment_is_redirected(spec: "MCPServerSpec", *, env: Optional[Mapping[str, str]]) -> bool:
    """True when ``UV_PROJECT_ENVIRONMENT`` moves the venv off ``<project>/.venv``.

    Both the declaration's own ``env`` block (which the subprocess inherits) and
    the arming environment are consulted, because either one reaches ``uv``.
    """

    if str(spec.env.get(_UV_PROJECT_ENVIRONMENT, "")).strip():
        return True
    source = os.environ if env is None else env
    return bool(str(source.get(_UV_PROJECT_ENVIRONMENT, "")).strip())


def _entrypoint_refusal(
    agent_ref: str,
    name: str,
    spec: "MCPServerSpec",
    *,
    env: Optional[Mapping[str, str]],
) -> Optional[WatcherArmingRefusal]:
    """Resolve a recognized ``uv run`` launcher's console script, or decline.

    ``None`` means "this server's entry point is not a static precondition this
    module can answer" — every such decline is typed-logged with the reason it
    declined, so a deployment that silently loses the check is still visible in
    the trace.
    """

    launcher = parse_uv_run_launcher(spec.command, spec.args)
    if launcher is None:
        _record_skip(_SKIP_LAUNCHER_SHAPE_UNMODELED, agent_ref, server=name)
        return None
    if not launcher.sync_disabled:
        _record_skip(_SKIP_LAUNCHER_SYNCS_ON_START, agent_ref, server=name)
        return None
    if _environment_is_redirected(spec, env=env):
        _record_skip(_SKIP_LAUNCHER_ENVIRONMENT_REDIRECTED, agent_ref, server=name)
        return None
    state = entrypoint_venv_state(launcher.project_dir, launcher.entrypoint)
    if not state:
        return None
    return WatcherArmingRefusal(
        reason=REFUSAL_WATCHER_ENTRYPOINT_MISSING,
        detail=(
            f"MCP server {name!r}: 'uv run --project {launcher.project_dir} --no-sync "
            f"{launcher.entrypoint}' cannot start because "
            f"{_VENV_STATE_DETAIL[state]} (run 'uv sync --project {launcher.project_dir}')"
        ),
        agent_ref=agent_ref,
        server=name,
        path=launcher.project_dir,
        entrypoint=launcher.entrypoint,
        venv_state=state,
        remedy=f"run 'uv sync --project {launcher.project_dir}'",
    )


def _refusal_for_declaration(
    agent_ref: str,
    name: str,
    declaration: Any,
    *,
    env: Optional[Mapping[str, str]],
) -> Optional[WatcherArmingRefusal]:
    """Validate ONE declared MCP server; ``None`` when it resolves."""

    from clio_agent.tools.mcp_config import spec_from_declaration  # noqa: PLC0415

    spec = spec_from_declaration(name, declaration, source=f"plugin-agent:{agent_ref}", env=env)
    if spec.validation_errors:
        variable = _unset_variable(spec.validation_errors)
        return WatcherArmingRefusal(
            reason=REFUSAL_WATCHER_UNMOUNTABLE,
            detail="; ".join(spec.validation_errors),
            agent_ref=agent_ref,
            server=name,
            variable=variable,
            remedy=(
                f"set the {variable} environment variable for the clio service, or update "
                f"the plugins of the {agent_ref} agent"
                if variable
                else f"fix the {name!r} MCP server declaration in the plugins of the "
                f"{agent_ref} agent"
            ),
        )
    if spec.transport != "stdio":
        return None
    for candidate in _project_directories(spec.args):
        if not candidate or not Path(candidate).expanduser().is_dir():
            return WatcherArmingRefusal(
                reason=REFUSAL_WATCHER_PROJECT_MISSING,
                detail=(
                    f"MCP server {name!r}: project directory {candidate!r} does not exist, "
                    f"so the stdio subprocess cannot start"
                ),
                agent_ref=agent_ref,
                server=name,
                path=candidate,
                remedy=f"reinstall the marketplace that provides the {agent_ref} agent",
            )
    return _entrypoint_refusal(agent_ref, name, spec, env=env)


def validate_watcher_arming(
    app: "FastAPI",
    *,
    session_id: str = "",
    workspace_id: str = "",
    agent_ref: str = "",
    env: Optional[Mapping[str, str]] = None,
    require_workspace: bool = True,
) -> Optional[WatcherArmingRefusal]:
    """Statically check that the spotter watcher could actually execute.

    Args:
        app: The GACT app (plugin service and workspace store).
        session_id: The session being armed, used to resolve its workspace
            (the provenance handoff root). Empty falls back to ``workspace_id``.
        workspace_id: Explicit workspace scope when no session id is available.
        agent_ref: The watcher agent to validate; empty resolves the
            configured one (``spotter.watcher_agent``).
        env: Environment mapping for ``${VAR}`` expansion. ``None`` (the
            runtime default) reads the real process environment; tests inject a
            mapping so they never mutate ambient env.
        require_workspace: ``False`` asks the deployment-level question (a
            session-defaults picker, which serves every workspace): a missing
            workspace root is then not a refusal, because every real arming
            names one. Arming itself always passes ``True``.

    Returns:
        The FIRST :class:`WatcherArmingRefusal` in declaration order, or
        ``None`` when every declared server resolves (including the "nothing
        declared" case, which is typed-logged rather than refused). Fail-fast is
        inherent: ``${VAR}`` expansion stops at the first unset variable, so a
        deployment missing two variables is fixed one named variable at a time.
    """

    from clio_agent.gact.spotter_watcher import _watcher_agent_ref  # noqa: PLC0415

    resolved_id = agent_ref or _watcher_agent_ref()
    if not resolved_id:
        return None
    try:
        servers, raw_declarations, workspace_root = _declared_watcher_servers(
            app, resolved_id, session_id=session_id, workspace_id=workspace_id
        )
    except ValueError as error:
        return WatcherArmingRefusal(
            reason=REFUSAL_WATCHER_UNMOUNTABLE,
            agent_ref=resolved_id,
            server="",
            detail=str(error),
        )
    for name, declaration in servers.items():
        refusal = _refusal_for_declaration(resolved_id, str(name), declaration, env=env)
        if refusal is not None:
            return refusal
    return _provenance_refusal(
        app,
        resolved_id,
        raw_declarations,
        workspace_root,
        require_workspace=require_workspace,
    )


def _provenance_refusal(
    app: "FastAPI",
    agent_ref: str,
    raw_declarations: Mapping[str, Any],
    workspace_root: Optional[Path],
    *,
    require_workspace: bool,
) -> Optional[WatcherArmingRefusal]:
    """Refuse when a server is handed clio's provenance config and it is unusable.

    Binding only for a declaration that references ``${CLIO_PROVENANCE_CONFIG}``:
    that server's config IS the handoff, so an unmet handoff requirement is a
    certain start-up failure, not a guess.
    """

    from clio_agent.gact.provenance.handoff import (  # noqa: PLC0415
        PROBLEM_WORKSPACE_UNRESOLVED,
        build_provenance_handoff,
    )
    from clio_agent.plugins.servers import (  # noqa: PLC0415
        PROVENANCE_CONFIG_VAR,
        references_variable,
    )

    for name, declaration in raw_declarations.items():
        if not references_variable(declaration, PROVENANCE_CONFIG_VAR):
            continue
        handoff = build_provenance_handoff(app, workspace_root=workspace_root)
        problems = [
            problem
            for problem in handoff.problems
            if require_workspace or problem.code != PROBLEM_WORKSPACE_UNRESOLVED
        ]
        if not problems:
            return None
        problem = problems[0]
        return WatcherArmingRefusal(
            reason=REFUSAL_WATCHER_PROVENANCE_UNAVAILABLE,
            detail=f"MCP server {str(name)!r}: {problem.detail} ({problem.code})",
            agent_ref=agent_ref,
            server=str(name),
            remedy=problem.remedy,
        )
    return None


def refuse_watcher_arming(
    app: "FastAPI",
    session: "Session",
    refusal: WatcherArmingRefusal,
    *,
    prior_approval_mode: str = "",
    restore_metadata: Optional[Mapping[str, Any]] = None,
) -> NoReturn:
    """Undo the just-persisted spotter-ai transition and raise the typed 422.

    Args:
        app: The GACT app (session store, for the rollback).
        session: The session whose transition into ``spotter-ai`` is refused.
        refusal: The typed reason from :func:`validate_watcher_arming`.
        prior_approval_mode: The mode the session held BEFORE this request.
            Empty means a fresh CREATE (there is no prior mode), whose rollback
            is deleting the just-minted row; otherwise the mode is restored.
        restore_metadata: For a re-arm of a session that stays in spotter-ai
            (its watcher model changed), the metadata to put back instead; the
            session keeps its mode and its current watcher.

    Raises:
        fastapi.HTTPException: Always — HTTP 422 whose ``ErrorInfo.error`` IS
            the stable reason, with the unresolvable spec detail in ``details``.
    """

    from fastapi import HTTPException  # noqa: PLC0415

    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    session_id = session.id
    if restore_metadata is not None:
        app.state.sessions.update(session_id, metadata_patch=dict(restore_metadata))
        rollback = f"metadata_restored:{','.join(sorted(restore_metadata))}"
    elif prior_approval_mode:
        app.state.sessions.update(session_id, approval_mode=prior_approval_mode)
        rollback = f"approval_mode_restored:{prior_approval_mode}"
    else:
        from clio_agent.gact.session_erase import erase_session_stores  # noqa: PLC0415

        # The minted row's events (``session.created``) are in clio-core: erased first.
        erase_session_stores(app, session_id, session, session.workspace_id)
        app.state.sessions.delete(session_id)
        rollback = "session_deleted"
    logger.warning(
        "spotter_watcher_arm_refused reason=%s session=%s agent=%s server=%s "
        "variable=%s path=%s entrypoint=%s venv_state=%s rollback=%s detail=%s",
        refusal.reason,
        session_id,
        refusal.agent_ref,
        refusal.server,
        refusal.variable,
        refusal.path,
        refusal.entrypoint,
        refusal.venv_state,
        rollback,
        refusal.detail,
    )
    trace.event(
        "SPOTTER",
        "spotter_watcher_arm_refused reason=%s session=%s agent=%s server=%s "
        "variable=%s path=%s entrypoint=%s venv_state=%s rollback=%s detail=%s",
        refusal.reason,
        session_id,
        refusal.agent_ref,
        refusal.server,
        refusal.variable,
        refusal.path,
        refusal.entrypoint,
        refusal.venv_state,
        rollback,
        refusal.detail,
    )
    raise HTTPException(
        status_code=422,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=refusal.reason,
                message=refusal.message,
                details=refusal.details(session_id),
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )
