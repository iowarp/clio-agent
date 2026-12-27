"""Grants on the record — boundary events, mid-session root grants, deny-mode egress (B5 #979).

Every effective-boundary change is a recorded DECISION by a user or the model, never a
deterministic clio choice (⚑ #974.8). This module is the owner of that record layer, built
entirely on the EXISTING permission gate + policy store — a new request KIND, not a new gate:

* :func:`apply_root_grant` — a mid-session workspace root grant: register the root into the
  ONE grant registry (:mod:`clio_agent.runtime.sandbox_roots`) so the fence + advisory twin
  widen LIVE on the next spawn, persist it on the workspace record, restart the workspace's
  resident fleet so an already-spawned, workspace-shared child actually picks up the widened
  territory (#1033 — otherwise ``grant_applied_live`` over-claims), and emit
  ``boundary.granted{kind: root}``. The restart is DRAIN-AWARE: a busy/leased fleet is never
  torn down mid-call — the grant defers to the next safe boundary and reports
  ``grant_restart_deferred_busy`` (never silence).
* deny-mode egress: :func:`workspace_deny_mode` reads the opt-in per-workspace flag;
  :func:`install_egress_gate` wires the chokepoint's CONNECT-time gate to consult the
  ``host_pattern`` policies and, on an unknown domain, open the EXISTING interactive
  permission gate via a ``network_egress`` request kind — resolution ``allow_workspace``
  derives a sticky ``host_pattern`` policy (``created_from_permission_id`` provenance) and
  emits ``boundary.granted{kind: domain}``.

Route layers (routes/workspaces.py, routes/permissions.py) call the thin emit/apply helpers
here; the god app modules never grow grant logic (no accretion).
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from clio_agent.gact.approval_wait_timing import track_approval_wait as _track_wait
from clio_agent.gact.permission_delivery import publish_permission_event as publish_permission
from clio_agent.gact.runtime.egress_workspace import (
    DENY_MODE_CONFIG_KEY,
    NETWORK_WRITE_GATE_CONFIG_KEY,
    REASON_EGRESS_CLIENT_GONE,
    REASON_EGRESS_DECISION_ERROR,
    REASON_EGRESS_DENIED_THIS_TURN,
    REASON_EGRESS_PERSON_DENIED,
    REASON_EGRESS_POLICY_DENY,
    REASON_EGRESS_PROMPT_CAP,
    REASON_EGRESS_PROMPT_UNWRITABLE,
    REASON_EGRESS_STORE_UNRESOLVED,
    REASON_EGRESS_TIMEOUT,
    REASON_EGRESS_WRITE_GATE_ERROR,
    REASON_EGRESS_WRITE_POLICY_DENY,
    WRITE_METHODS,
    _active_session_for_workspace,
    _record_egress_denied,
    _workspace_id_for_root,
    ask_session,
    host_rule_for,
    note_attribution,
    workspace_deny_mode,
    workspace_write_gate,
)
from clio_agent.gact.runtime.grant_revocation import revoke_root_grant
from clio_agent.gact.runtime.permission_actions import POLICY_ALLOWING, allows
from clio_agent.gact.runtime.permission_policies import (
    NETWORK_EGRESS_REQUEST_KIND,
    _host_action_for,
)
from clio_agent.gact.workspace_roots import GRANTED_ROOTS_CONFIG_KEY, same_root
from clio_agent.runtime.commitment_activity import track
from clio_agent.runtime.net_refusals import EgressDenial

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.runtime.net_chokepoint import EgressRecord

logger = logging.getLogger(__name__)

BOUNDARY_GRANTED_EVENT = "boundary.granted"
BOUNDARY_REVOKED_EVENT = "boundary.revoked"

#: Grant ``kind`` — a filesystem write-root boundary vs a network domain boundary.
KIND_ROOT = "root"
KIND_DOMAIN = "domain"

#: Grant ``scope`` — a single session vs the whole workspace.
SCOPE_SESSION = "session"
SCOPE_WORKSPACE = "workspace"

#: Who decided the grant (⚑ never deterministic clio): a direct user action, an interactive
#: model-driven request the user resolved, or a replay of a persisted sticky policy at boot.
GRANTOR_USER = "user"
GRANTOR_MODEL_REQUEST = "model-request"
GRANTOR_POLICY = "policy"
#: #1044 — the one-shot AI reviewer (ai-review mode) auto-decided the grant (recorded, never silent).
GRANTOR_REVIEWER = "reviewer"

#: Typed root-grant application reasons (no silent fallback). #1033 replaced the dead
#: ``grant_pending_respawn`` with the two real drain-aware fleet-restart outcomes: an idle fleet
#: restarts NOW (``grant_restarted_live``), a busy one defers to the next safe boundary
#: (``grant_restart_deferred_busy``). ``grant_applied_live`` is the honest reason when there is no
#: resident fleet child to restart (the next spawn reads the widened territory).
REASON_GRANT_LIVE = "grant_applied_live"  # no resident child: next spawn uses the widened territory
REASON_GRANT_RESTARTED_LIVE = "grant_restarted_live"  # resident fleet restarted → live now
REASON_GRANT_DEFERRED_BUSY = "grant_restart_deferred_busy"  # busy fleet: restart deferred to drain
REASON_GRANT_RECORDED_NO_FENCE = "grant_recorded_no_active_fence"  # floor: advisory-only widen
#: A restart-WIRING failure (the request itself raised): a resident child may keep stale territory,
#: so surface it honestly instead of collapsing to ``grant_applied_live`` (#1033).
REASON_GRANT_RESTART_FAILED = "grant_restart_failed"
REASON_GRANT_ROOT_MISSING = "grant_root_missing"  # absent, not creatable: no fence rules on it

#: An egress prompt waits for the person's answer, counted as turn progress (CT13); tests only.
_EGRESS_GATE_TIMEOUT_S: float | None = None

#: Bound on DISTINCT concurrently-pending deny-mode egress prompts (review finding 4): a flood
#: of unknown-domain CONNECTs must not spawn unbounded blocked prompts. Connects to the SAME
#: ``(workspace, host)`` COALESCE onto one prompt (below); once this many distinct prompts are
#: already open, a further distinct-host connect fails CLOSED with a typed reason (never blocks).
_MAX_CONCURRENT_EGRESS_PROMPTS = 32

#: Live deny-mode egress prompts, keyed ``(workspace_id, host)`` so concurrent connects to the
#: same domain share ONE user prompt + resolution. Each value is a small holder
#: ``{pid, event, row, waiters}``; the entry is dropped when the last waiter leaves.
_PENDING_EGRESS: dict[tuple[str, str], dict[str, Any]] = {}
_PENDING_EGRESS_LOCK = threading.Lock()

#: How often a waiting gate checks that its program still holds the connection, in seconds.
_EGRESS_ALIVE_POLL_S = 1.0
#: How long an ask nobody waits on stays open before it is withdrawn, in seconds: a client
#: that gave up often connects again at once (relay's probe opens a second ssh connection),
#: and that connection rejoins the same ask instead of raising a new one.
_EGRESS_WITHDRAW_GRACE_S = 10.0

#: Egress answers held past their connection (a "Deny" for the turn, an "Allow" for the turn or
#: session) live in :mod:`clio_agent.gact.runtime.egress_holds`; the workspace flags, typed
#: deny reasons and workspace lookups the gate reads, in :mod:`.egress_workspace`.


# --------------------------------------------------------------------------- #
# boundary.* semantic events
# --------------------------------------------------------------------------- #


def _emit_boundary(
    app: "FastAPI",
    event_type: str,
    *,
    kind: str,
    scope: str,
    grantor: str,
    pattern: str,
    workspace_id: str = "",
    session_id: str = "",
    created_from_permission_id: str = "",
    reason: str = "",
) -> None:
    """Emit one ``boundary.granted``/``boundary.revoked`` semantic event (SSE-listed). Guarded."""
    from clio_agent.gact.trace_attribution import workspace_trace_id  # noqa: PLC0415

    sid = (
        session_id
        or _active_session_for_workspace(app, workspace_id)
        or workspace_trace_id(workspace_id)
    )
    payload: dict[str, Any] = {
        "kind": kind,
        "scope": scope,
        "grantor": grantor,
        "pattern": pattern,
        "workspace_id": workspace_id,
    }
    if created_from_permission_id:
        payload["created_from_permission_id"] = created_from_permission_id
    if reason:
        payload["reason"] = reason
    verb = "granted" if event_type == BOUNDARY_GRANTED_EVENT else "revoked"
    try:
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        _emit_semantic_event(
            app,
            sid,
            event_type,
            status="completed",
            summary=f"{kind} boundary {verb} ({scope}): {pattern}",
            actor={"role": "runtime", "component": "grants", "grantor": grantor},
            subject={
                "kind": kind,
                "scope": scope,
                "pattern": pattern,
                "workspace_id": workspace_id,
            },
            payload=payload,
            workspace_id=workspace_id,
        )
    except Exception as exc:  # noqa: BLE001 - a boundary record must never break the mutation
        logger.warning(
            "boundary event emit skipped reason=boundary_emit_failed type=%s pattern=%s error=%r",
            event_type,
            pattern,
            exc,
        )


def emit_boundary_granted(
    app: "FastAPI",
    *,
    kind: str,
    scope: str,
    grantor: str,
    pattern: str,
    workspace_id: str = "",
    session_id: str = "",
    created_from_permission_id: str = "",
    reason: str = "",
) -> None:
    """Emit ``boundary.granted`` — a new effective write-root / domain boundary (B5 #979.1)."""
    _emit_boundary(
        app,
        BOUNDARY_GRANTED_EVENT,
        kind=kind,
        scope=scope,
        grantor=grantor,
        pattern=pattern,
        workspace_id=workspace_id,
        session_id=session_id,
        created_from_permission_id=created_from_permission_id,
        reason=reason,
    )


def emit_boundary_revoked(
    app: "FastAPI",
    *,
    kind: str,
    scope: str,
    grantor: str,
    pattern: str,
    workspace_id: str = "",
    session_id: str = "",
) -> None:
    """Emit ``boundary.revoked`` — an effective boundary removed (B5 #979.1)."""
    _emit_boundary(
        app,
        BOUNDARY_REVOKED_EVENT,
        kind=kind,
        scope=scope,
        grantor=grantor,
        pattern=pattern,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def emit_boundary_for_derived_policy(
    app: "FastAPI", row: dict[str, Any], policy: Optional[dict[str, Any]]
) -> None:
    """Emit ``boundary.granted{kind: domain}`` when a resolution derived a ``host_pattern``.

    Called from the permission-resolution route after
    :func:`_append_permission_policy_from_resolution`. Only a DOMAIN boundary (a deny-mode
    ``network_egress`` grant) is a ``boundary.*`` event here — a generic tool-permission
    sticky policy is not a write-root/domain boundary, so it emits nothing (precision).
    """
    if not isinstance(policy, dict):
        return
    host = str(policy.get("host_pattern") or "")
    if not host:
        return
    emit_boundary_granted(
        app,
        kind=str(policy.get("kind") or KIND_DOMAIN),  # domain, or browser_host (BR8)
        scope=SCOPE_WORKSPACE if str(policy.get("scope")) == SCOPE_WORKSPACE else SCOPE_SESSION,
        grantor=GRANTOR_MODEL_REQUEST,
        pattern=host,
        workspace_id=str(policy.get("scope_id") or "")
        if policy.get("scope") == SCOPE_WORKSPACE
        else "",
        session_id=str(row.get("session_id") or ""),
        created_from_permission_id=str(policy.get("created_from_permission_id") or ""),
    )


# --------------------------------------------------------------------------- #
# Mid-session workspace root grants
# --------------------------------------------------------------------------- #


def _grant_reason_for_fence() -> str:
    """The typed root-grant application reason for THIS process's resolved fence."""
    try:
        from clio_agent.runtime import sandbox  # noqa: PLC0415

        state = sandbox.current_state()
    except Exception:  # noqa: BLE001
        state = None
    if state is None or not getattr(state, "active", False):
        return REASON_GRANT_RECORDED_NO_FENCE
    # The surviving backends (Codex, Landlock) write the write territory PER SPAWN, so a
    # mid-session root grant takes effect on the child's next spawn — an applied-live grant.
    return REASON_GRANT_LIVE


def _fold_restart_into_reason(base_reason: str, restart_outcome: str) -> str:
    """Fold the fleet-restart outcome into the grant's typed reason (#1033 — no over-claim).

    A resident workspace-shared fleet child keeps its compile-time territory, so the
    ``grant_applied_live`` base reason over-claims until it respawns. This reports what actually
    happened: restarted now, deferred to a drain, or nothing resident (base per-fence reason).
    """
    from clio_agent.tools.reaper import (  # noqa: PLC0415
        RESTART_DEFERRED_BUSY,
        RESTART_RESTARTED_LIVE,
    )

    if restart_outcome == REASON_GRANT_RESTART_FAILED:
        return REASON_GRANT_RESTART_FAILED  # never folds to applied_live
    if restart_outcome == RESTART_RESTARTED_LIVE:
        return REASON_GRANT_RESTARTED_LIVE
    if restart_outcome == RESTART_DEFERRED_BUSY:
        return REASON_GRANT_DEFERRED_BUSY
    return base_reason  # no resident child / typed skip: the base per-fence reason is honest


def _request_fleet_restart(app: "FastAPI", workspace_root: str, *, widened: bool) -> str:
    """Ask the live agent to restart ``workspace_root``'s resident fleet (#1033). Guarded, typed.

    Returns a fleet-restart outcome string. A no-op (returns
    :data:`~clio_agent.tools.reaper.RESTART_NO_RESIDENT`) when the territory did not actually
    widen (an idempotent re-grant must not recycle the shared fleet — risk #1) or when no live
    agent is mounted (the unit / pre-agent context — a typed skip, never a silent success).
    Never raises: a restart-wiring failure returns ``REASON_GRANT_RESTART_FAILED`` (honest + logged).
    """
    from clio_agent.tools.reaper import RESTART_NO_RESIDENT  # noqa: PLC0415

    if not widened or not workspace_root:
        return RESTART_NO_RESIDENT
    agent = getattr(app.state, "agent", None)
    restart = getattr(agent, "request_fleet_restart", None) if agent is not None else None
    if not callable(restart):
        logger.debug(
            "fleet restart skipped reason=no_live_agent root=%s (unit/pre-agent context)",
            workspace_root,
        )
        return RESTART_NO_RESIDENT
    try:
        return str(restart(workspace_root))
    except Exception as exc:  # noqa: BLE001 — a restart-wiring failure must never break the grant
        # Honest failure, NOT no-resident (which folds to grant_applied_live): a resident child may
        # keep stale territory — surface it on the reason field, not only the log.
        logger.warning(
            "fleet restart failed reason=fleet_restart_failed root=%s error=%r",
            workspace_root,
            exc,
        )
        return REASON_GRANT_RESTART_FAILED


def apply_root_grant(
    app: "FastAPI",
    workspace_id: str,
    path: str,
    *,
    grantor: str = GRANTOR_USER,
    created_from_permission_id: str = "",
    emit: bool = True,
) -> dict[str, Any]:
    """Apply a mid-session workspace root grant on the record (B5 #979.3, #1033).

    Registers ``path`` as writable territory, persists it on the workspace record, restarts the
    resident fleet so an already-spawned child picks up the widened territory (#1033), then emits
    ``boundary.granted{kind: root}``. Returns ``{granted, pattern, reason, restart_deferred}`` with a
    typed ``reason``: ``grant_restarted_live`` (idle fleet restarted), ``grant_restart_deferred_busy``
    (busy fleet deferred to the next drain), ``grant_restart_failed`` (restart raised — a resident
    child may keep stale territory, surfaced honestly), ``grant_applied_live`` (nothing resident), or
    ``grant_recorded_no_active_fence`` (advisory floor). Never raises for a missing fence.
    """
    from clio_agent.runtime.sandbox_roots import register_write_root_grant  # noqa: PLC0415

    ws = app.state.workspaces.get(workspace_id)
    workspace_root = str(getattr(ws, "root_path", "") or "") if ws is not None else ""
    primary = same_root(workspace_root, path)
    resolved = (
        Path(workspace_root).expanduser().resolve()
        if primary
        else register_write_root_grant(workspace_root, path)
    )
    pattern = str(resolved)
    # Persist onto the workspace record (no new store — RULE 4) BEFORE the flush so ``update``
    # serialises the new list under the lock. ``widened`` tracks whether the territory ACTUALLY
    # changed (risk #1: an idempotent re-grant must not recycle the shared fleet).
    widened = not primary
    if ws is not None and not primary:
        existing = list(ws.config.get(GRANTED_ROOTS_CONFIG_KEY) or [])
        widened = not any(same_root(item, pattern) for item in existing)
        if widened:
            existing.append(pattern)
        ws.config[GRANTED_ROOTS_CONFIG_KEY] = existing
        app.state.workspaces.update(workspace_id, metadata_patch=None)  # flush + bump updated_at
    reason = applied_reason(app, workspace_root, resolved, widened=widened)
    if emit:
        emit_boundary_granted(
            app,
            kind=KIND_ROOT,
            scope=SCOPE_WORKSPACE,
            grantor=grantor,
            pattern=pattern,
            workspace_id=workspace_id,
            created_from_permission_id=created_from_permission_id,
            reason=reason,
        )
    return {
        "granted": reason != REASON_GRANT_ROOT_MISSING,
        "pattern": pattern,
        "reason": reason,
        "restart_deferred": reason == REASON_GRANT_DEFERRED_BUSY,
    }


def applied_reason(
    app: "FastAPI", workspace_root: str, folder: Path, *, widened: bool = True
) -> str:
    """Bring a registered grant to the workspace's servers; the typed reason it applies with.

    Call it after the territory is registered (risk #6: the rebuilt child must read the
    widened roots). The reason is what really happened, never an over-claim.
    """
    reason = _grant_reason_for_fence()
    if reason == REASON_GRANT_LIVE:
        # Active per-spawn fence: a resident workspace-shared child would keep its
        # compile-time territory, so restart it (drain-aware) and fold the real outcome.
        restart_outcome = _request_fleet_restart(app, workspace_root, widened=widened)
        reason = _fold_restart_into_reason(reason, restart_outcome)
    # On the advisory floor no fence enforces, so there is no resident child to restart.
    return reason if folder.exists() else REASON_GRANT_ROOT_MISSING


def workspace_keeps(app: "FastAPI", workspace_root: str, folder: Path) -> bool:
    """Whether a workspace on ``workspace_root`` has ``folder`` as a lasting grant."""
    return any(
        same_root(row.root_path, workspace_root)
        and any(
            same_root(item, str(folder)) for item in row.config.get(GRANTED_ROOTS_CONFIG_KEY) or []
        )
        for row in app.state.workspaces.list()
    )


def replay_persisted_root_grants(app: "FastAPI") -> None:
    """Replay each workspace's persisted root grants into the live registry (boot, guarded).

    A recorded grant must survive a restart (RULE 4: no new store — it rides the workspace
    record). Re-registers without emitting a boundary event (no NEW decision was made).
    """
    from clio_agent.runtime.sandbox_roots import register_write_root_grant  # noqa: PLC0415

    workspaces = getattr(app.state, "workspaces", None)
    if workspaces is None:
        return
    try:
        rows = workspaces.list()
    except Exception:  # noqa: BLE001 - boot replay is best-effort
        return
    for ws in rows:
        root = str(getattr(ws, "root_path", "") or "")
        for granted in getattr(ws, "config", {}).get(GRANTED_ROOTS_CONFIG_KEY, []) or []:
            try:
                register_write_root_grant(root, str(granted))
            except Exception as exc:  # noqa: BLE001
                logger.warning("root grant replay skipped reason=replay_failed error=%r", exc)


# --- Deny-mode egress gate (opt-in per workspace) ------------------------------- #


def _egress_gate_decision(app: "FastAPI", rec: "EgressRecord") -> str:
    """Decide allow/deny for one gated CONNECT (B5 #979.5). Returns ``"allow"``/``"deny"``.

    Consults the workspace's ``host_pattern`` policies in every mode: a person's ``deny`` rule
    refuses and an ``ask`` rule asks whether or not the workspace is in deny mode. Deny mode
    decides only a host no rule covers: an unknown domain opens the EXISTING
    interactive permission gate via a ``network_egress`` request kind and blocks the chokepoint
    connection thread until the user resolves it (or a typed timeout denial). A resolution of
    ``allow``/``allow_session``/``allow_workspace`` lets the CONNECT through and (for
    ``allow_workspace``) leaves a sticky ``host_pattern`` policy so subsequent CONNECTs need no
    gate; ``deny``/timeout blocks it with a recorded reason.

    FAIL-CLOSED IN DENY MODE (review finding 1). The chokepoint's own ``_gate_allows`` fails
    OPEN only for the genuinely-unwired case (no gate / deny mode off). Here, once a workspace
    is established as deny-mode — OR the store CANNOT be evaluated to prove it is NOT — any
    error fails CLOSED with a TYPED reason on the trace, never a silent allow on a boundary the
    user explicitly opted into (⚑ clio must not decide to allow).

    WRITE-GATE (N2). A WRITE-SHAPED egress (``rec.method`` in :data:`WRITE_METHODS` — so an
    opaque CONNECT tunnel, ``method=""``, is NEVER write-shaped, honouring the opacity limit)
    is consulted FIRST via :func:`_write_gate_decision`. When the workspace opts into the
    write-gate and the host is not already write-granted, it escalates to a human ask and
    returns its allow/deny; otherwise it returns ``None`` and the request falls through to the
    EXISTING read/deny-mode behaviour unchanged (reads are NEVER newly blocked by this slice).
    The write-gate fails CLOSED asymmetrically: if its decision RAISES, a write-shaped egress
    denies (a wiring bug must not silently allow a write) while a read is untouched by it and
    keeps failing OPEN (the chokepoint residual) — mirrors the B5 deny-mode fail-safe lesson.

    NON-PUBLIC TARGETS. A private, link-local or loopback host (``rec.network`` set, reached
    only through the Linux fence's relay tunnel or a Windows MXC child's own channel) always
    needs consent, whether or not the
    workspace is in deny mode: see :func:`_policy_egress_decision`.

    A RUN'S OWN LIST comes before all of it (:mod:`clio_agent.gact.run_network`): a host the
    run does not list is refused at once.
    """
    if refused := _refused_by_run(app, rec):
        return refused
    if rec.method in WRITE_METHODS:
        try:
            write_decision = _write_gate_decision(app, rec)
        except Exception as exc:  # noqa: BLE001 — a write-gate wiring bug fails CLOSED (deny), typed
            logger.warning(
                "egress write-gate decision failed reason=%s host=%s method=%s error=%r "
                "— failing closed (write)",
                REASON_EGRESS_WRITE_GATE_ERROR,
                rec.host,
                rec.method,
                exc,
            )
            return _record_egress_denied(
                app, "", (rec.host or ""), reason=REASON_EGRESS_WRITE_GATE_ERROR
            )
        if write_decision is not None:
            return write_decision
        # write-gate OFF / not applicable → fall through to the existing read/deny-mode path.
    if rec.network:
        return _policy_egress_decision(app, rec, None)
    try:
        workspace_id = _workspace_id_for_root(app, rec.workspace_root)
        deny = workspace_deny_mode(app, workspace_id)
    except Exception as exc:  # noqa: BLE001 — cannot prove NOT-deny → fail closed, typed
        logger.warning(
            "egress deny-mode unresolved reason=%s host=%s error=%r — failing closed",
            REASON_EGRESS_STORE_UNRESOLVED,
            rec.host,
            exc,
        )
        return _record_egress_denied(
            app, "", (rec.host or ""), reason=REASON_EGRESS_STORE_UNRESOLVED
        )
    # Deny mode decides only what a host NO rule covers: ask in deny mode, else ALLOW + RECORD
    # (B4). A rule the person set ("Ask every time", "Deny") holds in every mode.
    return _policy_egress_decision(app, rec, workspace_id, unmatched="ask" if deny else "allow")


def _refused_by_run(app: "FastAPI", rec: "EgressRecord") -> str:
    """The denial of a host the run behind ``rec`` does not list, else ``""``."""
    from clio_agent.gact import run_network  # noqa: PLC0415

    host = (rec.host or "").strip().lower()
    try:
        says = run_network.verdict(app, rec)
        if not says.refused:
            return ""
        session = app.state.sessions.get(says.session_id)
        workspace_id = str(getattr(session, "workspace_id", "") or "")
    except Exception as exc:  # noqa: BLE001 — whose run it is cannot be told: fail closed, typed
        logger.warning(
            "egress run list unresolved reason=%s host=%s error=%r — failing closed",
            REASON_EGRESS_DECISION_ERROR,
            rec.host,
            exc,
        )
        return _record_egress_denied(app, "", host, reason=REASON_EGRESS_DECISION_ERROR)
    return _record_egress_denied(
        app,
        workspace_id,
        host,
        reason=run_network.EGRESS_NOT_ALLOWED,
        session_id=says.session_id,
    )


def _policy_egress_decision(
    app: "FastAPI", rec: "EgressRecord", workspace_id: str | None, *, unmatched: str = "ask"
) -> str:
    """Decide by the workspace's ``host_pattern`` policies; a host no rule covers gets
    ``unmatched`` (``ask`` opens the person's question, ``allow`` lets it through).

    Used for every egress the gate decides, and for a private, link-local or loopback host
    (``rec.network`` set, ``workspace_id`` ``None``): only the Linux fence's relay tunnel
    and a Windows MXC child's own channel reach such a host, and only with consent (a rule
    such as the shipped ``relay-sites`` one counts), whether or not the workspace is in deny mode.
    Any error refuses the connection with a typed reason.
    """
    resolved = workspace_id or ""
    host = (rec.host or "").strip().lower()
    try:
        if workspace_id is None:
            resolved = _workspace_id_for_root(app, rec.workspace_root)
        action = _host_action_for(app, workspace_id=resolved, host=host, port=rec.port)
        if action == "deny":
            rule = host_rule_for(app, workspace_id=resolved, host=host, port=rec.port)
            return _record_egress_denied(
                app, resolved, host, reason=REASON_EGRESS_POLICY_DENY, rule=rule
            )
        if action in POLICY_ALLOWING or (not action and unmatched == "allow"):
            return "allow"
        return _prompt_egress(app, resolved, rec, rule=action == "ask")
    except Exception as exc:  # noqa: BLE001 — an egress decision error must fail closed, typed
        logger.warning(
            "egress decision failed reason=%s host=%s network=%s error=%r — failing closed",
            REASON_EGRESS_DECISION_ERROR,
            rec.host,
            rec.network,
            exc,
        )
        return _record_egress_denied(app, resolved, host, reason=REASON_EGRESS_DECISION_ERROR)


def _write_gate_decision(app: "FastAPI", rec: "EgressRecord") -> Optional[str]:
    """Decide a WRITE-SHAPED egress under the opt-in write-gate (N2). ``None`` = not applicable.

    Called from :func:`_egress_gate_decision` ONLY for a write-shaped egress (``rec.method`` in
    :data:`WRITE_METHODS`). Returns:

    * ``None`` — the workspace does NOT opt into the write-gate (DEFAULT), so the request falls
      through to the existing read/deny-mode behaviour unchanged (no new gating, legitimate
      fleet POSTs keep working);
    * ``"allow"`` — the write host is already write-GRANTED (a workspace ``host_pattern`` grant
      covers it, reusing the existing host-policy check) — sticky, no re-prompt;
    * ``"deny"`` — a ``host_pattern`` deny policy matches the write host (typed record); or the
      human declined / the prompt timed out;
    * the interactive gate's allow/deny — an un-granted write host under the write-gate is
      escalated to a WRITE-labelled permission ask (:func:`_prompt_egress`, ``write=True``).

    Raising here (e.g. a store failure resolving the workspace) is caught by the caller and
    fails CLOSED for the write — this function never swallows an error into a silent allow.
    """
    workspace_id = _workspace_id_for_root(app, rec.workspace_root)
    if not workspace_write_gate(app, workspace_id):
        return None  # write-gate OFF (default) → existing behaviour, no new gating
    host = (rec.host or "").strip().lower()
    action = _host_action_for(app, workspace_id=workspace_id, host=host, port=rec.port)
    if action in POLICY_ALLOWING:
        return "allow"  # already write-granted (sticky) — no prompt
    if action == "deny":
        rule = host_rule_for(app, workspace_id=workspace_id, host=host, port=rec.port)
        return _record_egress_denied(
            app, workspace_id, host, reason=REASON_EGRESS_WRITE_POLICY_DENY, rule=rule
        )
    return _prompt_egress(app, workspace_id, rec, write=True)


def _prompt_egress(
    app: "FastAPI",
    workspace_id: str,
    rec: "EgressRecord",
    *,
    write: bool = False,
    rule: bool = False,
) -> str:
    """Open the interactive gate for an un-granted egress domain; block until resolved.

    Serves the escalation kinds: a deny-mode unknown domain or a host a person's "Ask every
    time" rule covers (any verb, ``write=False``, ``rule`` naming the second), and an
    N2 WRITE-shaped egress (``write=True``) — the row is labelled distinctly so the approver sees
    whether it is a WRITE. The request KIND stays :data:`NETWORK_EGRESS_REQUEST_KIND` either way
    (a new request kind, not a new gate — ⚑ #974.8), so an ``allow_workspace`` resolution derives
    the same sticky ``host_pattern`` grant that both gates consult on the next connect.

    Concurrent connects to the SAME ``(workspace, host)`` COALESCE onto one pending prompt
    (review finding 4) — one user decision unblocks every waiter. Distinct concurrently-open
    prompts are bounded by :data:`_MAX_CONCURRENT_EGRESS_PROMPTS`; over the cap a further
    distinct-host connect fails CLOSED with a typed reason (never unbounded blocked prompts).

    A "Deny" answer holds for that host for the rest of its turn, "Allow once" for that host and
    port for the rest of its turn, and "Allow for this session" for the session
    (:mod:`egress_holds`): a client that opens many connections (ssh retries, a scheduler's
    submit and status commands) is asked once. A UDP association's destinations (``rec.group``)
    that wait together share one ask instead, listing each (:mod:`egress_group`).

    When every program waiting on an ask has closed its connection (its own connect timeout gave
    up), the ask is withdrawn as cancelled after :data:`_EGRESS_WITHDRAW_GRACE_S`, unless a new
    connection rejoined it, so no card waits for an answer nobody will use.
    """
    from clio_agent.gact.runtime import egress_group, egress_holds  # noqa: PLC0415

    host = (rec.host or "").strip().lower()
    port = int(rec.port or 0)
    # The ask, and its records, go to the conversation whose call caused the egress.
    attributed, attribution = ask_session(app, workspace_id, rec.child_id, rec.group)
    key = egress_group.prompt_key(workspace_id, host, rec, attributed)
    deny = partial(_record_egress_denied, app, workspace_id, host, session_id=attributed)
    from clio_agent.gact import run_network  # noqa: PLC0415

    # A host the run lists, or a run nobody watches: no question to ask.
    settled = run_network.without_asking(app, rec, asked_of=attributed, rule=rule)
    if settled:
        return "allow" if settled == "allow" else deny(reason=run_network.EGRESS_NOT_ALLOWED)
    if egress_holds.denied_this_turn(app, workspace_id, host, write):
        return deny(reason=REASON_EGRESS_DENIED_THIS_TURN)
    if egress_holds.allowed_still(app, workspace_id, host, port, write, attributed):
        return "allow"
    with _PENDING_EGRESS_LOCK:
        prompt = _PENDING_EGRESS.get(key)
        is_creator = not egress_group.reusable(prompt, rec)
        if is_creator:
            if len(_PENDING_EGRESS) >= _MAX_CONCURRENT_EGRESS_PROMPTS:
                return deny(reason=REASON_EGRESS_PROMPT_CAP)
            pid = f"perm_{uuid.uuid4().hex[:12]}"
            if write:
                summary = (
                    f"network WRITE egress ({rec.method}) to {host}:{rec.port} requested "
                    "(write gate)"
                )
            elif rec.network:
                summary = (
                    f"network egress to {host}:{rec.port} requested ({rec.network} address, "
                    "not a public host)"
                )
            elif rule:
                summary = f"network egress to {host}:{rec.port} requested (a rule asks)"
            else:
                summary = f"network egress to {host}:{rec.port} requested (deny mode)"
            on_port = "" if port in (80, 443) else f" on port {port}"
            prompt = {
                "pid": pid,
                "event": threading.Event(),
                "row": {
                    "id": pid,
                    "session_id": attributed,
                    "kind": NETWORK_EGRESS_REQUEST_KIND,
                    "egress_kind": "write" if write else "read",
                    "tool_call": {
                        "tool_name": NETWORK_EGRESS_REQUEST_KIND,
                        "input": {
                            "host": host,
                            "port": rec.port,
                            "method": rec.method,
                            "write": write,
                            "network": rec.network,
                        },
                    },
                    "summary": summary,
                    "title": f"{'Send data to' if write else 'Connect to'} {host}{on_port}",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "status": "pending",
                },
                "waiters": 0,
                "hold": (workspace_id, host, port, write),
            }
            note_attribution(prompt["row"], attribution, rec.child_id)
            _PENDING_EGRESS[key] = prompt
        # Non-creator path took an existing (non-None) entry; creator path just built one.
        assert prompt is not None
        joined = egress_group.join(prompt["row"], rec, host) if rec.group else ""
        if joined == egress_group.FULL:
            return deny(reason=REASON_EGRESS_PROMPT_CAP)
        prompt["waiters"] += 1
    row, evt = prompt["row"], prompt["event"]
    if is_creator:
        try:
            app.state.permission_events[row["id"]] = evt
            app.state.permissions[row["id"]] = row
        except Exception as exc:  # noqa: BLE001 — a wedged prompt store must fail SAFE (deny)
            app.state.permission_events.pop(row["id"], None)
            with _PENDING_EGRESS_LOCK:
                _PENDING_EGRESS.pop(key, None)
            logger.warning(
                "egress prompt store failed reason=%s error=%r",
                REASON_EGRESS_PROMPT_UNWRITABLE,
                exc,
            )
            return deny(reason=REASON_EGRESS_PROMPT_UNWRITABLE)
        _emit_egress_requested(app, str(row.get("session_id") or ""), row)
    elif joined == egress_group.ADDED:  # the open ask now lists this destination too
        publish_permission(
            app, "permission.requested", owner_session_id=row["session_id"], payload=row
        )
    on_prompt = getattr(rec, "on_prompt", None)
    if callable(on_prompt):
        on_prompt()
    with track(True, session_id=str(row.get("session_id") or "") or None), _track_wait(row):
        resolved, gone = _await_egress_answer(evt, rec)
    with _PENDING_EGRESS_LOCK:
        prompt["waiters"] -= 1
        if prompt["waiters"] <= 0 and _PENDING_EGRESS.get(key) is prompt:
            if gone and not evt.is_set():
                _schedule_egress_withdrawal(app, key, prompt)
            else:
                _PENDING_EGRESS.pop(key, None)
    if gone:
        return deny(reason=REASON_EGRESS_CLIENT_GONE)
    if not resolved:
        row["status"] = "timeout"
        return deny(reason=REASON_EGRESS_TIMEOUT)
    _hold_once(app, prompt)
    if allows(str(row.get("action") or "deny")):
        return "allow"
    return EgressDenial(REASON_EGRESS_PERSON_DENIED)  # the answer itself is already recorded


def _await_egress_answer(evt: threading.Event, rec: "EgressRecord") -> tuple[bool, bool]:
    """Wait for the person's answer: ``(answered, program_gone)``.

    The wait has no deadline (CT13) but ends when the program that asked closes its connection,
    since nobody then waits on the answer.
    """
    alive = getattr(rec, "alive", None)
    if alive is None:
        return evt.wait(timeout=_EGRESS_GATE_TIMEOUT_S), False
    timeout = _EGRESS_GATE_TIMEOUT_S
    while True:
        step = _EGRESS_ALIVE_POLL_S if timeout is None else min(_EGRESS_ALIVE_POLL_S, timeout)
        if evt.wait(timeout=step):
            return True, False
        if not alive():
            return evt.is_set(), not evt.is_set()
        if timeout is not None:
            timeout -= step
            if timeout <= 0:
                return False, False


def _hold_once(app: "FastAPI", prompt: dict[str, Any]) -> None:
    """Hold the person's answer for later connections, once per ask, by whichever waiter (or
    the withdrawal) sees it first: the connection that raised it may have gone (it gave up),
    and the one that rejoined it is not its creator."""
    from clio_agent.gact.runtime import egress_group  # noqa: PLC0415

    with _PENDING_EGRESS_LOCK:
        if prompt.get("held"):
            return
        prompt["held"] = True
    workspace_id, host, port, write = prompt["hold"]
    egress_group.hold_answer(app, workspace_id, prompt["row"], host, port, write)


def _schedule_egress_withdrawal(
    app: "FastAPI", key: tuple[str, str], prompt: dict[str, Any]
) -> None:
    """Withdraw ``prompt`` after the grace unless a connection rejoined it (caller holds lock)."""
    timer = threading.Timer(_EGRESS_WITHDRAW_GRACE_S, _withdraw_egress_ask, (app, key, prompt))
    timer.daemon = True
    timer.start()


def _withdraw_egress_ask(app: "FastAPI", key: tuple[str, str], prompt: dict[str, Any]) -> None:
    """Withdraw an ask nobody waits on: its work was cancelled, nobody refused it.

    The row resolves as cancelled (``permission_request_cancelled``) through the ordinary
    resolution path, so the card leaves every view; no answer is held for later connections.
    """
    from clio_agent.gact.folder_access import FOLDER_RESOLUTION_LOCK  # noqa: PLC0415
    from clio_agent.gact.permission_gate import resolve_permission  # noqa: PLC0415 - cycle
    from clio_agent.gact.permission_timeout import REASON_PERMISSION_CANCELLED  # noqa: PLC0415

    with _PENDING_EGRESS_LOCK:
        if prompt["waiters"] > 0 or _PENDING_EGRESS.get(key) is not prompt:
            return
        _PENDING_EGRESS.pop(key, None)
    row = prompt["row"]
    if row.get("status") != "pending":  # answered while nobody waited: later connections use it
        _hold_once(app, prompt)
        return
    try:
        with FOLDER_RESOLUTION_LOCK:
            if row.get("status") != "pending":
                return
            row["reason"] = REASON_PERMISSION_CANCELLED
        resolve_permission(app, prompt["pid"], "deny", grantor="system")
        logger.info(
            "egress ask withdrawn reason=%s permission_id=%s host=%s",
            REASON_EGRESS_CLIENT_GONE,
            prompt["pid"],
            row.get("tool_call", {}).get("input", {}).get("host", ""),
        )
    except Exception as exc:  # noqa: BLE001 - a withdrawal must never take down the timer thread
        logger.warning("egress ask withdrawal failed permission_id=%s error=%r", prompt["pid"], exc)


def clear_egress_denials() -> None:
    """Forget every held egress answer (test isolation seam)."""
    from clio_agent.gact.runtime import egress_holds  # noqa: PLC0415

    egress_holds.clear()


def _emit_egress_requested(app: "FastAPI", session_id: str, row: dict[str, Any]) -> None:
    """Publish ``permission.requested`` (semantic + bus) for a deny-mode egress prompt."""
    try:
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        _emit_semantic_event(
            app,
            session_id,
            "permission.requested",
            status="pending",
            summary=str(row.get("summary") or "network egress requested"),
            actor={"role": "runtime", "component": "net-chokepoint"},
            subject={"permission_id": row["id"], "kind": NETWORK_EGRESS_REQUEST_KIND},
            payload=row,
        )
    except Exception as exc:  # noqa: BLE001 - the emit must never wedge the gate
        logger.debug("egress permission.requested emit skipped error=%r", exc)
    publish_permission(app, "permission.requested", owner_session_id=session_id, payload=row)


def install_egress_gate(app: "FastAPI") -> Optional[Callable[["EgressRecord"], str]]:
    """Wire the chokepoint's CONNECT-time deny-mode gate to THIS app (server lifespan, guarded).

    Registers a closure over ``app`` so the runtime-side chokepoint never imports gact. The
    gate is consulted at connection OPEN, before the upstream dial; a workspace NOT in deny mode
    always returns allow (the B4 default is ALLOW + RECORD), so wiring it is inert until a
    workspace opts in. Returns the installed closure (``None`` when wiring failed).
    """
    try:
        from clio_agent.runtime.net_chokepoint import set_egress_gate  # noqa: PLC0415

        def gate(rec: "EgressRecord") -> str:
            return _egress_gate_decision(app, rec)

        set_egress_gate(gate)
        return gate
    except Exception as exc:  # noqa: BLE001 - gate wiring is best-effort, never blocks boot
        logger.warning("egress gate wiring skipped reason=egress_gate_wire_failed error=%r", exc)
        return None


__all__ = [
    "BOUNDARY_GRANTED_EVENT",
    "BOUNDARY_REVOKED_EVENT",
    "DENY_MODE_CONFIG_KEY",
    "GRANTED_ROOTS_CONFIG_KEY",
    "NETWORK_WRITE_GATE_CONFIG_KEY",
    "WRITE_METHODS",
    "GRANTOR_MODEL_REQUEST",
    "GRANTOR_POLICY",
    "GRANTOR_REVIEWER",
    "GRANTOR_USER",
    "KIND_DOMAIN",
    "KIND_ROOT",
    "REASON_GRANT_DEFERRED_BUSY",
    "REASON_GRANT_LIVE",
    "REASON_GRANT_RECORDED_NO_FENCE",
    "REASON_GRANT_RESTART_FAILED",
    "REASON_GRANT_RESTARTED_LIVE",
    "SCOPE_SESSION",
    "SCOPE_WORKSPACE",
    "apply_root_grant",
    "clear_egress_denials",
    "revoke_root_grant",
    "emit_boundary_for_derived_policy",
    "emit_boundary_granted",
    "emit_boundary_revoked",
    "install_egress_gate",
    "replay_persisted_root_grants",
    "workspace_deny_mode",
    "workspace_write_gate",
]
