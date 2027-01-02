"""Permission-policy data machinery for the GACT server (#714 decomposition).

SPEC §6.11.b permission policies are declarative ``allow``/``deny``/``ask`` rules
consulted at the permission boundary. This module is the single
owner of the *data* layer behind them -- validation, on-disk load/flush, and the
derivation of a sticky policy from an ``allow_session``/``allow_workspace``
permission resolution -- so both the request handlers in
:mod:`clio_agent.gact.routes.permissions` and the ``build_app`` startup path in
:mod:`clio_agent.gact.app` share one implementation instead of duplicating it.

It is a near-leaf: it imports only stdlib + the wire ``types`` it needs nothing
of, reaches state exclusively through the ``app.state`` attributes it is handed
(``permission_policies``, ``permission_policies_path``, ``sessions``), and never
imports :mod:`clio_agent.gact.app` (preserving the no-cycle invariant). The
*enforcement* side (``_policy_action_for_tool`` / ``_guard_direct_destructive_action``)
stays in ``app.py`` and reuses :func:`_permission_path_from_args` from here.

Responsibilities:

* :data:`_PERMISSION_POLICY_SCOPES` / :data:`_PERMISSION_POLICY_ACTIONS` -- the
  allowed ``scope`` / ``action`` enumerations surfaced to the client on a 422.
* :func:`_permission_path_from_args` -- extract the file path a tool call targets
  (shared with the gate-enforcement helpers in ``app.py``).
* :func:`_validate_permission_policies` -- atomically validate+normalize a
  ``PUT /v1/policies`` body (and the persisted rows on load).
* :func:`_load_permission_policies` / :func:`_flush_permission_policies` -- read
  and write the persisted policy list.
* :func:`_append_permission_policy_from_resolution` -- turn an
  ``allow_session``/``allow_workspace`` permission resolution into a sticky policy.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime.conversation_rules import conversation_for
from clio_agent.gact.runtime.default_network_rules import SEEDED_KEY, read_seeded
from clio_agent.gact.runtime.egress_group import listed_hosts
from clio_agent.gact.runtime.grant_resolver import (
    _VALID_KINDS as VALID_KINDS,  # kind enumeration owner (B4 #1057 — validate at the boundary)
)
from clio_agent.gact.runtime.grant_resolver import (
    ANY_WORKSPACE,
    EXTERNAL_MCP_CONTEXT_KIND,
    KIND_BROWSER_CERTIFICATE,
    KIND_BROWSER_HOST,
    KIND_DOMAIN,
    KIND_READ,
    migrate_priorities,
    next_append_priority,
    resolve,
)
from clio_agent.gact.runtime.permission_actions import (
    POLICY_ACTIONS,
    POLICY_ALLOWING,
    is_over_wide_browser_host_pattern,
    site_domain_for_host,
)
from clio_agent.gact.runtime.policy_fields import unknown_field_message, unknown_fields
from clio_agent.runtime.relay_sites import RELAY_SITES

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: Held by every change of the rule list and its file: requests change it on the event
#: loop and on worker threads, and a change made from a copy would drop another's row.
POLICY_LOCK = threading.RLock()

_PERMISSION_POLICY_SCOPES = {"session", "workspace"}
_PERMISSION_POLICY_ACTIONS = set(POLICY_ACTIONS)

#: The request kind on a pending-row for a deny-mode egress prompt (B5 #979.5). It rides the
#: SAME interactive permission gate as a destructive tool call — a new request KIND, not a new
#: gate (⚑ #974.8) — so ``allow_workspace`` derives a sticky ``host_pattern`` policy below.
NETWORK_EGRESS_REQUEST_KIND = "network_egress"
#: The request kind of the browser's per-host question (browser plan BR8). Its sticky answer
#: is a ``browser_host`` row, not a ``domain`` row: browsing a site with the person's sign-ins
#: is a different grant from a sandboxed process reaching a host.
BROWSER_HOST_REQUEST_KIND = KIND_BROWSER_HOST
#: Host rows whose explicit kind validation keeps (never stamped ``domain``).
_BROWSER_HOST_KINDS = frozenset({KIND_BROWSER_HOST, KIND_BROWSER_CERTIFICATE})


def _permission_host_from_args(args: Mapping[str, Any]) -> str:
    """Return the egress host a ``network_egress`` request targets (B5 #979.5).

    The deny-mode chokepoint prompt stores the requested authority host under ``host`` (the
    ``used web:<domain>`` vocabulary), so an ``allow_workspace`` resolution derives a sticky
    ``host_pattern`` policy from it — the domain analogue of ``path_pattern``.
    """

    value = args.get("host")
    return value.strip().lower() if isinstance(value, str) and value.strip() else ""


def _permission_path_from_args(args: Mapping[str, Any]) -> str:
    """Return the first file path a tool call targets, for policy path matching."""

    for key in ("path", "output_path", "target_path"):
        value = args.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def standing_scope(args: Mapping[str, Any], actions: Any = None) -> dict[str, Any]:
    """The place a lasting (session or workspace) allow of this call covers, for its row.

    A call that targets a path is allowed, for the rest of the session or workspace, in
    the folder that holds that path and below. The person answered for writing in that
    place: not for that one file (every new file would ask again), nor for every path
    the tool reaches (other folders keep their own question). A relative path that has
    no workspace to ground it gets no folder, so its allow stays on the exact path. A
    question that names its answers (``actions``) without a lasting one gets none.
    """

    raw = _permission_path_from_args(args)
    if not raw or (actions and not {"allow_session", "allow_workspace"} & set(actions)):
        return {}
    target = Path(raw).expanduser()
    if not target.is_absolute():
        from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

        if not (root := get_active_tool_workspace_root()):
            return {}
        target = Path(root) / target
    return {"standing_scope": {"folder": str(target.resolve(strict=False).parent)}}


def _standing_path_pattern(row: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    """The ``path_pattern`` a lasting allow stores: its row's folder, else the exact path."""

    scope = row.get("standing_scope")
    folder = str(scope.get("folder") or "") if isinstance(scope, Mapping) else ""
    if folder:
        return os.path.join(glob.escape(folder), "*")  # fnmatch's * crosses separators
    return _permission_path_from_args(args)


def _validate_permission_policies(
    policies: list[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and normalize `/v1/policies` rows.

    Invalid permission policies are a safety bug: silently dropping or storing
    a typoed deny rule can make a user believe a destructive action is blocked
    when it is not. Return every validation error so the caller can reject the
    whole update atomically.
    """

    clean: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for index, raw_policy in enumerate(policies):
        if not isinstance(raw_policy, dict):
            errors.append(
                {
                    "index": index,
                    "field": "policy",
                    "message": "policy must be an object",
                }
            )
            continue

        policy = dict(raw_policy)
        scope_raw = policy.get("scope")
        action_raw = policy.get("action")
        scope = scope_raw.strip().lower() if isinstance(scope_raw, str) else ""
        action = action_raw.strip().lower() if isinstance(action_raw, str) else ""
        policy_has_errors = False

        for field in unknown_fields(policy):
            policy_has_errors = True
            errors.append(
                {"index": index, "field": field, "message": unknown_field_message(policy, field)}
            )
        if scope not in _PERMISSION_POLICY_SCOPES:
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "scope",
                    "message": "scope must be one of session, workspace",
                }
            )
        if action not in _PERMISSION_POLICY_ACTIONS:
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "action",
                    "message": (
                        "action must be one of allow, allow_session, allow_workspace, deny, ask"
                    ),
                }
            )

        # B4 #1057: an EXPLICIT ``kind`` must be one of the resolver's valid discriminators.
        # Reject garbage (e.g. ``"Domain"``, a typo) with a typed reason rather than letting it
        # fall through :func:`grant_resolver._kind_admitted` to the legacy host-presence
        # classification, where a mis-cased kind would silently mis-route the row (⚑ no-silent-
        # fallback). Absence is legitimate — the kind is synthesized from row shape at match time.
        kind_raw = policy.get("kind")
        if kind_raw is not None and (
            not isinstance(kind_raw, str) or kind_raw.strip() not in VALID_KINDS
        ):
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "kind",
                    "message": f"kind must be one of {', '.join(sorted(VALID_KINDS))} when present",
                }
            )

        for field in (
            "scope_id",
            "tool_name_pattern",
            "path_pattern",
            "host_pattern",
            "fingerprint",
        ):
            value = policy.get(field)
            if value is not None and not isinstance(value, str):
                policy_has_errors = True
                errors.append(
                    {
                        "index": index,
                        "field": field,
                        "message": f"{field} must be a string when present",
                    }
                )

        # The P0.2 (#1060) axis fields ``modes``/``on`` are optional list[str] narrowing filters.
        # A malformed axis (not a list, or a non-string entry) must be REJECTED with a typed reason,
        # never silently coerced or dropped (⚑ no-silent-fallback) — a typoed axis that were silently
        # ignored would widen a plan/hook grant the user believed was scoped.
        for field in ("modes", "on"):
            value = policy.get(field)
            if value is None:
                continue
            if not isinstance(value, list):
                policy_has_errors = True
                errors.append(
                    {
                        "index": index,
                        "field": field,
                        "message": f"{field} must be a list of strings when present",
                    }
                )
            elif not all(isinstance(entry, str) for entry in value):
                policy_has_errors = True
                errors.append(
                    {
                        "index": index,
                        "field": field,
                        "message": f"{field} entries must all be strings",
                    }
                )

        # A malformed priority must be REJECTED with a typed reason, never silently defaulted
        # (⚑ no-silent-fallback). Absence is legitimate — the load-time migration assigns a
        # stable descending priority. ``bool`` is an ``int`` subclass but never a valid priority.
        priority_raw = policy.get("priority")
        if priority_raw is not None and (
            not isinstance(priority_raw, int) or isinstance(priority_raw, bool)
        ):
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "priority",
                    "message": "priority must be an integer when present",
                }
            )

        host_raw = policy.get("host_pattern")
        if (
            isinstance(host_raw, str)
            and host_raw
            and str(policy.get("kind") or KIND_DOMAIN).strip() == KIND_DOMAIN
        ):
            head, sep, tail = host_raw.rpartition(":")
            names_port = sep and (":" not in head or (head.startswith("[") and head.endswith("]")))
            if host_raw.strip().lower() == RELAY_SITES:
                names_port = False
            if names_port and not (tail.isascii() and tail.isdigit() and 1 <= int(tail) <= 65535):
                policy_has_errors = True
                errors.append(
                    {
                        "index": index,
                        "field": "host_pattern",
                        "message": "a domain host_pattern's :port must be a number 1-65535",
                    }
                )
        if (
            isinstance(host_raw, str)
            and host_raw
            and str(policy.get("kind") or "").strip() == KIND_BROWSER_HOST
            and action in POLICY_ALLOWING
            and is_over_wide_browser_host_pattern(host_raw)
        ):
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "host_pattern",
                    "message": "browser_host allow host_pattern cannot be a public suffix",
                }
            )
        if str(policy.get("kind") or "").strip() == KIND_READ and (
            not str(policy.get("path_pattern") or "").strip() or policy.get("host_pattern")
        ):
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "path_pattern",
                    "message": f"a {KIND_READ} rule needs a path_pattern and no host_pattern",
                }
            )
        if policy.get("scope_id") == ANY_WORKSPACE and scope != "workspace":
            policy_has_errors = True
            errors.append(
                {
                    "index": index,
                    "field": "scope_id",
                    "message": f"scope_id {ANY_WORKSPACE!r} (every workspace) needs scope workspace",
                }
            )

        if policy_has_errors:
            continue

        policy["scope"] = scope
        policy["action"] = action
        # B4 #1057: a host-bearing row is a DOMAIN grant — stamp ``kind="domain"`` and drop any
        # stray ``tool_name_pattern`` (legacy domain rows persisted a ``"*"`` glob that let the row
        # bleed into a ``kind="tool"`` resolve). This self-heals the persisted shape on the next
        # flush; ``grant_resolver._kind_admitted`` is the belt-and-suspenders match-time guard for
        # any un-normalized in-memory row.
        # An explicit browser host kind keeps its kind: rewriting it to ``domain`` turned a
        # saved browser grant into a process-egress row on the next load, where the browser's
        # resolve no longer found it (browser addendum B).
        if str(policy.get("host_pattern") or ""):
            if str(policy.get("kind") or "").strip() not in _BROWSER_HOST_KINDS:
                policy["kind"] = KIND_DOMAIN
            policy.pop("tool_name_pattern", None)
        clean.append(policy)
    return clean, errors


def _without_unknown_fields(rows: list[Any]) -> list[Any]:
    """``rows`` without the fields no rule has, which an earlier version saved unread.

    The rule itself stays: dropping a stored ``deny`` for a field that never did anything
    would loosen what is in force.
    """

    kept: list[Any] = []
    for row in rows:
        unknown = unknown_fields(row) if isinstance(row, dict) else []
        if unknown:
            logger.warning(
                "dropped fields no permission rule has reason=policy_unknown_field_dropped "
                "fields=%s rule=%s",
                ",".join(unknown),
                json.dumps(row, sort_keys=True, default=str),
            )
            row = {key: value for key, value in row.items() if key not in unknown}
        kept.append(row)
    return kept


def _unknown_to_this_clio(path: Path) -> list[dict[str, Any]]:
    """The stored rules of a scope, action or kind this CLIO does not have: a newer one's.

    None of them is in force here. A save writes them back, for the CLIO that knows them.
    """

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("policies") if isinstance(data, Mapping) else None

    def unknown(row: dict[str, Any]) -> bool:
        scope, action, kind = (row.get(name) for name in ("scope", "action", "kind"))
        return (
            (isinstance(scope, str) and scope.strip().lower() not in _PERMISSION_POLICY_SCOPES)
            or (
                isinstance(action, str) and action.strip().lower() not in _PERMISSION_POLICY_ACTIONS
            )
            or (isinstance(kind, str) and kind.strip() not in VALID_KINDS)
        )

    return [
        row
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and unknown(row)
    ]


def _load_permission_policies(path: Path | None) -> list[dict[str, Any]]:
    """Load persisted permission policies, ignoring invalid rows."""

    if path is None or not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable/invalid policy file yields no policies
        return []
    raw = data.get("policies", []) if isinstance(data, Mapping) else []
    if not isinstance(raw, list):
        return []
    clean, errors = _validate_permission_policies(_without_unknown_fields(raw))
    for err in errors:
        if err.get("message") == "browser_host allow host_pattern cannot be a public suffix":
            idx = err.get("index")
            dropped = raw[idx] if isinstance(idx, int) and 0 <= idx < len(raw) else {}
            logger.warning(
                "dropped over-wide browser_host policy reason=over_wide_browser_host_grant_dropped "
                "host_pattern=%s",
                dropped.get("host_pattern") if isinstance(dropped, Mapping) else "",
            )
    for row in _unknown_to_this_clio(path):
        logger.warning(
            "permission rule not in force reason=policy_of_a_newer_clio rule=%s",
            json.dumps(row, sort_keys=True, default=str),
        )
    # Migrate on load: legacy rows without a priority gain a unique descending priority by
    # insertion index (first row highest), so the priority-banded resolver reproduces this
    # store's historical first-match order exactly (P0.1 #1059).
    return migrate_priorities(clean)


def _flush_permission_policies(app: "FastAPI") -> None:
    """Persist the current permission policy list, if configured."""

    path = getattr(app.state, "permission_policies_path", None)
    if path is None:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with POLICY_LOCK:
        # The shipped-default record survives every save, so a removed default stays removed.
        seeded = getattr(app.state, "seeded_default_rules", None)
        if seeded is None:
            seeded = read_seeded(path) or {}
        rules = [*app.state.permission_policies, *_unknown_to_this_clio(path)]
        body: dict[str, Any] = {"policies": rules}
        if seeded:
            body[SEEDED_KEY] = seeded
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)


def _append_permission_policy_from_resolution(
    app: "FastAPI",
    *,
    row: Mapping[str, Any],
    action: str,
) -> dict[str, Any] | None:
    """Persist allow_session/allow_workspace decisions as policy rules."""

    if action not in {"allow_session", "allow_workspace"}:
        return None
    session_id = str(row.get("session_id") or "")
    raw_tool_call = row.get("tool_call")
    tool_call: Mapping[str, Any] = raw_tool_call if isinstance(raw_tool_call, Mapping) else {}
    tool_name = str(tool_call.get("tool_name") or "*")
    raw_args = tool_call.get("input")
    args: Mapping[str, Any] = raw_args if isinstance(raw_args, Mapping) else {}
    session = app.state.sessions.get(session_id) if session_id else None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    scope_id = conversation_for(app, session_id) if action == "allow_session" else workspace_id
    policy = {
        "scope": "session" if action == "allow_session" else "workspace",
        "scope_id": scope_id,
        "tool_name_pattern": tool_name,
        "action": "allow",
        "created_from_permission_id": str(row.get("id") or ""),
    }
    # A deny-mode egress prompt (B5 #979.5) is a ``network_egress`` request kind: an
    # ``allow_workspace`` resolution derives a sticky ``host_pattern`` policy (the domain
    # analogue of ``path_pattern``) the chokepoint consults, NOT a file path_pattern.
    if str(row.get("kind") or "") == NETWORK_EGRESS_REQUEST_KIND:
        host = _permission_host_from_args(args)
        if not host:
            # B4 #1057: a hostless egress resolution has no domain SUBJECT. Stamping
            # ``kind="domain"`` with an empty ``host_pattern`` would persist a permanently inert,
            # subject-less row (:func:`grant_resolver._policy_pattern_matches` never matches an
            # empty host pattern). Refuse to derive a policy and record the typed reason instead
            # of silently writing an unmatchable grant (⚑ no-silent-fallback).
            logger.warning(
                "egress sticky policy skipped reason=egress_grant_missing_host "
                "session=%s permission=%s",
                session_id,
                str(row.get("id") or ""),
            )
            return None
        # B4 #1057: the derived sticky row is a DOMAIN grant — stamp ``kind="domain"`` and drop the
        # tool glob copied in above, so it can never bleed into a ``kind="tool"`` resolve (the stray
        # ``"*"`` glob was the fleet-egress kind-bleed vector).
        policy["host_pattern"] = host
        policy["kind"] = KIND_DOMAIN
        policy.pop("tool_name_pattern", None)
        # A UDP association's ask (egress_group) covers each destination host it listed.
        for other in listed_hosts(args)[1:]:
            _appended(app, {**policy, "host_pattern": other})
        return _appended(app, policy)
    if str(row.get("kind") or "") == BROWSER_HOST_REQUEST_KIND:
        host = _permission_host_from_args(args)
        if not host:
            logger.warning("browser host policy skipped reason=browser_grant_missing_host")
            return None
        site = site_domain_for_host(host)
        if is_over_wide_browser_host_pattern(site):
            logger.warning(
                "browser host policy skipped reason=browser_grant_public_suffix_skipped "
                "host=%s site=%s",
                host,
                site,
            )
            return None
        policy["host_pattern"] = site
        policy["kind"] = KIND_BROWSER_HOST
        policy.pop("tool_name_pattern", None)
        return _appended(app, policy)
    if path_pattern := _standing_path_pattern(row, args):
        policy["path_pattern"] = path_pattern
    return _appended(app, policy)


def append_surface_consent_policies(
    app: "FastAPI", *, row: Mapping[str, Any], policy: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Grant the other view-only tools a surface consent covers, beside ``policy``.

    A person who let a server act from its surface (``row["consent"]``) answered for
    every view-only tool of that server, so each one gets the same sticky allow as the
    tool that asked. A tool already allowed in that scope is not granted twice.
    """

    from clio_agent.gact import surface_consent  # noqa: PLC0415

    if str(row.get("kind") or "") != EXTERNAL_MCP_CONTEXT_KIND or policy.get("path_pattern"):
        return []
    tools = surface_consent.granted_tools(row)
    asked = str(policy.get("tool_name_pattern") or "")
    if not tools or asked not in tools:
        return []
    scope, scope_id = policy.get("scope"), policy.get("scope_id")
    held = {
        str(existing.get("tool_name_pattern") or "")
        for existing in app.state.permission_policies
        if existing.get("scope") == scope
        and existing.get("scope_id") == scope_id
        and existing.get("action") == "allow"
        and not existing.get("path_pattern")
        and not existing.get("kind")
    }
    granted: list[dict[str, Any]] = []
    for tool in tools:
        if tool in held:
            continue
        granted.append(
            _appended(
                app,
                {
                    "scope": scope,
                    "scope_id": scope_id,
                    "tool_name_pattern": tool,
                    "action": "allow",
                    "created_from_permission_id": str(row.get("id") or ""),
                },
            )
        )
    return granted


def _appended(app: "FastAPI", policy: dict[str, Any]) -> dict[str, Any]:
    """Append ``policy`` as a sticky runtime grant, in its own strictly-lowest priority band.

    A sticky grant appended at runtime must be evaluated LAST (lowest precedence) to preserve the
    historical first-match order (P0.1 #1059 follow-up). Stamping an explicit ``priority`` here
    -- strictly below every existing row's effective priority -- is required: leaving it unset lets
    :func:`resolve`'s live migration derive ``total - index``, which can collide with the current
    lowest-priority (often already-migrated legacy) row and wrongly trigger the most-restrictive
    tie-break. See :func:`~clio_agent.gact.runtime.grant_resolver.next_append_priority`.
    """

    with POLICY_LOCK:
        policies = app.state.permission_policies
        policy["priority"] = next_append_priority(policies)
        policies.append(policy)
    return policy


#: Marker key stamped on a row projected from a parent session onto its spawned child, so
#: the inheritance is queryable in the persisted store rather than indistinguishable from a
#: row the user authored directly against the child.
INHERITED_FROM_SESSION = "inherited_from_session_id"

#: The only actions a spawn may project. ``allow``/``allow_session``/``allow_workspace`` would
#: WIDEN the child beyond the parent's posture, which spawn must never do.
_INHERITABLE_ACTIONS = frozenset({"ask", "deny"})


def inherit_child_session_policies(
    app: "FastAPI", parent_session_id: str, child_session_id: str
) -> list[dict[str, Any]]:
    """Project a parent's narrowing session-scoped policy rows onto a spawned child.

    A child inherits the parent's WIDENING axis (``approval_mode``) at spawn. The
    NARROWING axis has to compose the same way: a session-scoped ``ask``/``deny`` row
    is keyed to the parent's session id, and
    :func:`~clio_agent.gact.runtime.grant_resolver._scope_matches` admits a session
    row only for that exact id -- so without this projection a call the parent would
    prompt for (the explicit-``ask`` escape hatch that survives even ``bypass``) runs
    unprompted in the child.

    Each projection copies the source row verbatim except for ``scope_id``, preserving
    its ``priority`` band, subject patterns and ``modes``/``on`` axes, so the child
    resolves the call exactly as the parent does.

    Args:
        app: The GACT application whose ``state.permission_policies`` holds the rows.
        parent_session_id: The spawning parent's session id.
        child_session_id: The freshly minted child's session id.

    Returns:
        The rows appended for the child, in source order; empty when the parent carries
        no narrowing session-scoped rows.
    """

    policies = getattr(app.state, "permission_policies", None)
    if not isinstance(policies, list) or not parent_session_id or not child_session_id:
        return []
    projected: list[dict[str, Any]] = []
    for policy in list(policies):
        if not isinstance(policy, Mapping):
            continue
        if str(policy.get("scope") or "").lower() != "session":
            continue
        if str(policy.get("scope_id") or "") != parent_session_id:
            continue
        if str(policy.get("action") or "").lower() not in _INHERITABLE_ACTIONS:
            continue
        row = dict(policy)
        row["scope_id"] = child_session_id
        row[INHERITED_FROM_SESSION] = parent_session_id
        projected.append(row)
    if projected:
        with POLICY_LOCK:
            app.state.permission_policies.extend(projected)
        logger.info(
            "child session inherits parent narrowing policies "
            "reason=child_policy_inheritance parent=%s child=%s count=%d",
            parent_session_id,
            child_session_id,
            len(projected),
        )
    return projected


def _host_action_for(
    app: "FastAPI",
    *,
    workspace_id: str,
    host: str,
    port: int = 0,
) -> str:
    """Return the first matching WORKSPACE-scoped ``host_pattern`` policy action (B5 #979.5).

    Consulted by the deny-mode egress chokepoint gate: a workspace-scoped ``host_pattern``
    fnmatch (the ``path_pattern`` shape, applied to the requested authority host) whose action
    is ``allow``/``allow_workspace`` lets the CONNECT through with no gate; ``deny`` blocks it.
    ``""`` means no host policy matched (the caller then opens the interactive gate). A
    ``host:port`` rule matches only a connection to that ``port``.

    SESSION-scoped ``host_pattern`` policies are DELIBERATELY NOT honoured here (review
    finding 2). The egress a fleet child opens is workspace-SHARED — one persistent confined
    child serves every session in the workspace, and the ``EgressRecord`` carries no session id
    — so a connection cannot be attributed to a single session. Honouring a session-scoped host
    grant on an unattributable connection would let the MORE-restrictive ``allow_session`` choice
    LEAK to every session/workspace (broader than ``allow_workspace``). A session-scoped host
    grant that cannot be attributed must therefore NOT widen the boundary: it is skipped, so the
    connection re-prompts (fail-safe) rather than silently allowing global egress. A missing
    ``scope_id`` on a WORKSPACE row is also NOT treated as a wildcard here — an empty workspace
    scope_id would match every workspace, the same leak — so it is skipped.

    A thin shim over :func:`~clio_agent.gact.runtime.grant_resolver.resolve` (``kind="domain"``),
    which encodes this leak guard as the domain kind's per-kind scope rule. Kept as a named shim
    because :mod:`clio_agent.gact.runtime.grants` binds it (and monkeypatches it in tests).
    """

    return resolve(
        "domain",
        host,
        policies=getattr(app.state, "permission_policies", []),
        workspace_id=workspace_id,
        port=port,
    )
